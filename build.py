#!/usr/bin/env python3
import subprocess, sys
cmd = [sys.executable, "-m", "PyInstaller", "--noconfirm", "--onefile", "--windowed",
       "--name", "puppy-monitor", "--collect-all", "monitorcore", "puppy_monitor.py"]
print("Running:", " ".join(cmd)); raise SystemExit(subprocess.call(cmd))
