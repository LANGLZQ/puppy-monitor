#!/usr/bin/env python3
"""小狗任务管理器入口：无参数开 GUI，子命令/--cli 走 CLI。"""
from monitorcore.cli import main

if __name__ == "__main__":
    raise SystemExit(main())
