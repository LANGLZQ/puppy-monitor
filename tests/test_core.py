import json, tempfile, unittest
from pathlib import Path
import sys
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from monitorcore import core
from monitorcore.core import (Monitor, check_alerts, cpu_percent, disk_info,
                              export_history, export_snapshot, gpu_info,
                              human_bytes, list_processes, net_rates,
                              parse_meminfo, parse_net_dev, parse_nvidia_smi_csv,
                              parse_proc_stat, parse_process_stat)

class MonitorTest(unittest.TestCase):
    def test_parse_proc_stat_and_cpu_percent(self):
        text = "cpu  100 0 100 800 0 0 0 0 0 0\ncpu0 50 0 50 400 0 0 0 0 0 0\nintr 123\n"
        parsed = parse_proc_stat(text)
        self.assertIn("cpu", parsed); self.assertIn("cpu0", parsed)
        # 总增量 1000，idle 增量 500 -> 50%
        self.assertEqual(cpu_percent([100, 0, 100, 800], [350, 0, 350, 1300]), 50.0)
        self.assertEqual(cpu_percent([0, 0, 0, 100], [0, 0, 0, 200]), 0.0)  # 全 idle
        self.assertEqual(cpu_percent([0, 0, 0, 0], [0, 0, 0, 0]), 0.0)      # 无增量不除零

    def test_parse_meminfo(self):
        info = parse_meminfo("MemTotal:       16384000 kB\nMemAvailable:    8192000 kB\n")
        self.assertEqual(info["MemTotal"], 16384000 * 1024)
        self.assertEqual(info["MemAvailable"], 8192000 * 1024)

    def test_parse_net_dev_and_rates(self):
        text = ("Inter-|   Receive  |  Transmit\n face |bytes packets\n"
                "  eth0: 1000000 10 0 0 0 0 0 0 500000 10 0 0 0 0 0 0\n")
        parsed = parse_net_dev(text)
        self.assertEqual(parsed["eth0"]["rx_bytes"], 1000000)
        self.assertEqual(parsed["eth0"]["tx_bytes"], 500000)
        cur = {"eth0": {"rx_bytes": 3000000, "tx_bytes": 1500000}}
        rates = net_rates(parsed, cur, 2.0)
        self.assertEqual(rates["eth0"]["rx_bps"], 1000000.0)
        self.assertEqual(rates["eth0"]["tx_bps"], 500000.0)
        self.assertEqual(net_rates(parsed, cur, 0), {})

    def test_parse_process_stat_with_spaces_in_name(self):
        # comm 含空格和括号时也要解析对
        fields = ["S"] + ["0"] * 10 + ["150", "50"] + ["0"] * 4 + ["3"] + ["0"] * 5
        text = f"1234 (my (weird) proc) " + " ".join(fields)
        proc = parse_process_stat(text)
        self.assertEqual(proc["pid"], 1234)
        self.assertEqual(proc["name"], "my (weird) proc")
        self.assertEqual(proc["state"], "S")
        self.assertEqual(proc["cpu_time_ticks"], 200)
        self.assertEqual(proc["threads"], 3)

    def test_parse_nvidia_smi(self):
        gpus = parse_nvidia_smi_csv("NVIDIA GeForce RTX 4060, 35, 2048, 8188\n坏行\n")
        self.assertEqual(len(gpus), 1)
        self.assertEqual(gpus[0]["util_percent"], 35.0)

    def test_human_bytes(self):
        self.assertEqual(human_bytes(512), "512.0 B")
        self.assertEqual(human_bytes(1536), "1.5 KB")
        self.assertTrue(human_bytes(2 * 1024 ** 3).endswith("GB"))

    def test_disk_info_real(self):
        disks = disk_info(["/"])
        self.assertEqual(len(disks), 1)
        self.assertGreater(disks[0]["total"], 0)
        self.assertTrue(0 <= disks[0]["percent"] <= 100)

    def test_alerts_thresholds(self):
        snap = {"cpu_percent": 95.0, "memory": {"percent": 50.0},
                "disks": [{"path": "/", "percent": 99.0}]}
        alerts = check_alerts(snap)
        self.assertEqual({a["metric"] for a in alerts}, {"cpu", "disk"})
        self.assertEqual(check_alerts(snap, {"cpu": 99, "disk": 99.5}), [])
        self.assertEqual(check_alerts({"cpu_percent": None, "memory": {}, "disks": []}), [])

    def test_snapshot_structure(self):
        monitor = Monitor()
        monitor.sample()
        snap = monitor.snapshot()
        for key in ("time", "cpu_percent", "per_core", "memory", "disks",
                    "net_rates", "processes", "gpu", "alerts", "notes"):
            self.assertIn(key, snap)
        if core.IS_LINUX:
            self.assertIsNotNone(snap["cpu_percent"])
            self.assertGreater(snap["memory"]["total"], 0)

    def test_history_ring_buffer(self):
        monitor = Monitor(history_size=3)
        history = monitor.collect_history(samples=5, interval=0.01)
        self.assertEqual(len(history), 3)  # 环形缓冲只保留最近 3 条
        self.assertIn("cpu_percent", history[-1])

    def test_processes_sorted_and_filtered(self):
        if not core.IS_LINUX:
            self.assertEqual(list_processes(), [])
            return
        procs = list_processes(sort_by="mem", limit=10)
        self.assertTrue(procs)
        rss = [p["rss_bytes"] for p in procs]
        self.assertEqual(rss, sorted(rss, reverse=True))
        by_name = list_processes(sort_by="name", limit=0)
        names = [p["name"].lower() for p in by_name]
        self.assertEqual(names, sorted(names))
        filtered = list_processes(keyword=procs[0]["name"], limit=0)
        self.assertTrue(all(procs[0]["name"].lower() in p["name"].lower() for p in filtered))

    def test_gpu_info_honest_when_absent(self):
        info = gpu_info()
        self.assertIn("supported", info)
        if not info["supported"]:
            self.assertTrue(info["note"])  # 不支持必须说明原因

    def test_export_json_and_csv(self):
        monitor = Monitor(); monitor.sample()
        snap = monitor.snapshot()
        with tempfile.TemporaryDirectory() as tmp:
            jpath = Path(tmp) / "snap.json"
            export_snapshot(snap, jpath, "json")
            loaded = json.loads(jpath.read_text(encoding="utf-8"))
            self.assertEqual(loaded["time"], snap["time"])
            cpath = Path(tmp) / "snap.csv"
            export_snapshot(snap, cpath, "csv")
            self.assertIn("CPU占用%", cpath.read_text(encoding="utf-8-sig"))
            hpath = Path(tmp) / "history.csv"
            export_history(list(monitor.history), hpath, "csv")
            self.assertIn("时间", hpath.read_text(encoding="utf-8-sig"))
            with self.assertRaises(ValueError):
                export_snapshot(snap, Path(tmp) / "x.xml", "xml")

if __name__ == "__main__":
    unittest.main()
