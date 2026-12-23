import json, os, tempfile, unittest
from pathlib import Path
import sys
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from monitorcore import core
from monitorcore.core import (Monitor, aggregate_processes, annotate_process_cpu,
                              check_alerts, compare_snapshots, export_history,
                              health_summary, load_config, parse_thresholds,
                              parse_uptime, process_tree, save_config,
                              scan_large_dirs)

def proc(pid, name, rss=100, cpu_s=1.0, cpu_pct=None, ppid=1, threads=1, mem_pct=1.0):
    return {"pid": pid, "ppid": ppid, "name": name, "state": "S", "rss_bytes": rss,
            "cpu_seconds": cpu_s, "cpu_percent": cpu_pct, "threads": threads,
            "mem_percent": mem_pct}

class V11Test(unittest.TestCase):
    def test_annotate_process_cpu(self):
        prev = [proc(1, "a", cpu_s=10.0), proc(2, "b", cpu_s=5.0)]
        cur = [proc(1, "a", cpu_s=11.0), proc(2, "b", cpu_s=5.0), proc(3, "c", cpu_s=1.0)]
        annotate_process_cpu(prev, cur, 2.0)
        self.assertEqual(cur[0]["cpu_percent"], 50.0)   # 1秒CPU/2秒墙钟
        self.assertEqual(cur[1]["cpu_percent"], 0.0)
        self.assertIsNone(cur[2]["cpu_percent"])        # 新进程无基线
        annotate_process_cpu(prev, cur, 0)              # 不除零
        self.assertEqual(cur[0]["cpu_percent"], 50.0)

    def test_aggregate_top(self):
        procs = [proc(1, "chrome", rss=300, cpu_pct=10), proc(2, "chrome", rss=200, cpu_pct=5),
                 proc(3, "code", rss=400, cpu_pct=50)]
        by_mem = aggregate_processes(procs, sort_by="mem")
        self.assertEqual(by_mem[0]["name"], "chrome")
        self.assertEqual((by_mem[0]["count"], by_mem[0]["rss_bytes"], by_mem[0]["cpu_percent"]),
                         (2, 500, 15.0))
        self.assertEqual(aggregate_processes(procs, sort_by="cpu_pct")[0]["name"], "code")
        self.assertEqual(aggregate_processes([], limit=5), [])

    def test_process_tree(self):
        procs = [proc(1, "init", ppid=0), proc(2, "child", ppid=1),
                 proc(3, "grand", ppid=2), proc(9, "orphan", ppid=999)]
        flat = process_tree(procs)
        depths = {p["pid"]: p["depth"] for p in flat}
        self.assertEqual(depths, {1: 0, 2: 1, 3: 2, 9: 0})
        self.assertEqual([p["pid"] for p in flat], [1, 2, 3, 9])
        cyclic = process_tree([proc(1, "a", ppid=2), proc(2, "b", ppid=1)])
        self.assertEqual(len(cyclic), 2)  # 环不死循环、不丢进程

    def test_thresholds_parse_validate_config(self):
        self.assertEqual(parse_thresholds("cpu=80, mem=85.5"), {"cpu": 80.0, "mem": 85.5})
        self.assertEqual(parse_thresholds(""), {})
        for bad in ("cpu", "gpu=80", "cpu=101", "cpu=abc", "cpu=-1"):
            with self.assertRaises(ValueError):
                parse_thresholds(bad)
        with tempfile.TemporaryDirectory() as tmp:
            save_config({"thresholds": {"cpu": 70}}, tmp)
            self.assertEqual(load_config(tmp)["thresholds"], {"cpu": 70.0})
            Path(tmp, "config.json").write_text("{坏json", encoding="utf-8")
            self.assertEqual(load_config(tmp), {"thresholds": {}})  # 损坏回退不崩
            with self.assertRaises(ValueError):
                save_config({"thresholds": {"cpu": 999}}, tmp)

    def test_alerts_levels_and_swap(self):
        snap = {"cpu_percent": 96.0, "memory": {"percent": 91.0, "swap_total": 100,
                "swap_percent": 95.0}, "disks": []}
        alerts = {a["metric"]: a for a in check_alerts(snap)}
        self.assertEqual(alerts["cpu"]["level"], "严重")   # 96 >= 90+5
        self.assertEqual(alerts["mem"]["level"], "警告")
        self.assertEqual(alerts["swap"]["level"], "严重")
        self.assertEqual(check_alerts(snap, {"cpu": 99, "mem": 99, "swap": 99}), [])

    def test_health_summary(self):
        good = health_summary({"cpu_percent": 10, "memory": {"percent": 20},
                               "disks": [{"path": "/", "percent": 30}]})
        self.assertEqual((good["score"], good["grade"], good["bottleneck"]), (100, "良好", "disk:/"))
        bad = health_summary({"cpu_percent": 95, "memory": {"percent": 92}, "disks": []})
        self.assertLess(bad["score"], 60); self.assertEqual(bad["grade"], "告警")
        self.assertIsNone(health_summary({})["score"])

    def test_scan_large_dirs_readonly(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "big").mkdir(); (root / "small").mkdir()
            (root / "big" / "a.bin").write_bytes(b"x" * 5000)
            (root / "big" / "b.bin").write_bytes(b"x" * 3000)
            (root / "small" / "c.bin").write_bytes(b"x" * 100)
            (root / "top.bin").write_bytes(b"x" * 1000)
            try:
                os.symlink(root / "big" / "a.bin", root / "link.bin")
            except OSError:
                pass
            result = scan_large_dirs(tmp, limit=5)
            self.assertTrue(result["dirs"][0]["path"].endswith("big"))
            self.assertEqual(result["dirs"][0]["bytes"], 8000)  # 符号链接不重复计数
            self.assertTrue(result["files"][0]["path"].endswith("a.bin"))
            self.assertFalse(result["truncated"])
            capped = scan_large_dirs(tmp, limit=5, max_entries=1)
            self.assertTrue(capped["truncated"])
            with self.assertRaises(ValueError):
                scan_large_dirs(str(root / "不存在"))

    def test_compare_snapshots(self):
        old = {"time": "t1", "cpu_percent": 20.0, "memory": {"percent": 50.0},
               "disks": [{"path": "/", "percent": 40.0}],
               "processes": [proc(1, "a", rss=100, cpu_s=1), proc(2, "gone", rss=50)]}
        new = {"time": "t2", "cpu_percent": 80.0, "memory": {"percent": 45.0},
               "disks": [{"path": "/", "percent": 41.0}],
               "processes": [proc(1, "a", rss=300, cpu_s=3), proc(3, "new", rss=70)]}
        diff = compare_snapshots(old, new)
        self.assertEqual(diff["cpu_percent_delta"], 60.0)
        self.assertEqual(diff["mem_percent_delta"], -5.0)
        self.assertEqual(diff["disk_percent_delta"], {"/": 1.0})
        self.assertEqual(diff["processes_added"][0]["name"], "new")
        self.assertEqual(diff["processes_removed"][0]["name"], "gone")
        self.assertEqual(diff["processes_changed"][0]["rss_delta_bytes"], 200)

    def test_parse_uptime(self):
        self.assertEqual(parse_uptime("90061.5 123.4")["human"], "1天1小时1分")
        self.assertEqual(parse_uptime("3600 0")["seconds"], 3600)
        self.assertIsNone(parse_uptime("坏"))

    def test_snapshot_v11_fields_and_history_csv(self):
        monitor = Monitor(thresholds={"cpu": 99})
        monitor.sample()
        snap = monitor.snapshot()
        for key in ("uptime", "health", "top_processes", "process_count"):
            self.assertIn(key, snap)
        if core.IS_LINUX:
            self.assertIsNotNone(snap["uptime"])
            self.assertGreater(snap["process_count"], 0)
            self.assertTrue(all("cpu_percent" in p and "mem_percent" in p and "ppid" in p
                                for p in snap["processes"]))
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "h.csv"
            export_history(list(monitor.history), path, "csv")
            text = path.read_text(encoding="utf-8-sig")
            for col in ("Swap占用%", "磁盘最高占用%", "网络下载B/s", "告警数"):
                self.assertIn(col, text)

    def test_cli_help_and_parser(self):
        from monitorcore.cli import build_parser
        help_text = build_parser().format_help()  # help 里 % 未转义会在此崩
        for cmd in ("top", "disk-scan", "compare", "config"):
            self.assertIn(cmd, help_text)
        args = build_parser().parse_args(["--thresholds", "cpu=80", "top", "--sort", "mem"])
        self.assertEqual((args.cmd, args.sort), ("top", "mem"))

if __name__ == "__main__":
    unittest.main()
