import tempfile, unittest
from pathlib import Path
from monitorcore.core import sensors_info, append_history_jsonl, load_history_jsonl, history_summary
class V12(unittest.TestCase):
    def test_sensors_fake_sys(self):
        with tempfile.TemporaryDirectory() as tmp:
            bat=Path(tmp)/"class/power_supply/BAT0"; bat.mkdir(parents=True)
            (bat/"type").write_text("Battery"); (bat/"capacity").write_text("87"); (bat/"status").write_text("Discharging")
            tz=Path(tmp)/"class/thermal/thermal_zone0"; tz.mkdir(parents=True)
            (tz/"type").write_text("cpu"); (tz/"temp").write_text("52300")
            s=sensors_info(tmp); self.assertTrue(s["supported"])
            self.assertEqual(s["batteries"][0]["capacity_percent"],87.0)
            self.assertEqual(s["temperatures"][0]["celsius"],52.3)
    def test_sensors_unsupported(self):
        with tempfile.TemporaryDirectory() as tmp:
            s=sensors_info(tmp); self.assertFalse(s["supported"]); self.assertIn("未",s["note"])
    def test_history_roundtrip_and_summary(self):
        samples=[{"time":f"t{i}","cpu_percent":95.0,"memory":{"percent":50.0},"alerts":[{}]} for i in range(4)]
        with tempfile.TemporaryDirectory() as tmp:
            p=Path(tmp)/"h.jsonl"; append_history_jsonl(p,samples)
            with p.open("a") as f: f.write("坏行\n")
            loaded=load_history_jsonl(p); self.assertEqual(len(loaded),4)
        summ=history_summary(samples,{"cpu":90})
        self.assertEqual(summ["cpu"]["avg"],95.0); self.assertEqual(summ["alerts"],4)
        self.assertEqual(len(summ["sustained_alerts"]),1)
    def test_summary_empty(self):
        self.assertEqual(history_summary([])["count"],0)
if __name__=="__main__": unittest.main()
