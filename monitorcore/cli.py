"""小狗任务管理器命令行。无参数开 GUI；--cli 或子命令走 CLI。只读监控，不结束进程。"""
import argparse, json, sys, time
from pathlib import Path
from .core import (Monitor, aggregate_processes, annotate_process_cpu,
                   append_history_jsonl, compare_snapshots, export_history,
                   export_snapshot, history_summary, human_bytes, list_processes,
                   load_config, load_history_jsonl, parse_thresholds,
                   process_tree, save_config, scan_large_dirs, sensors_info)

def build_parser():
    p = argparse.ArgumentParser(prog="puppy-monitor", description="小狗任务管理器（只读监控，无广告）")
    p.add_argument("--data-dir", help="数据目录（默认 ~/.puppy-monitor，存告警阈值配置）")
    p.add_argument("--cli", action="store_true", help="强制命令行模式")
    p.add_argument("--thresholds", default="",
                   help="告警阈值，如 cpu=80,mem=85,disk=90,swap=90（覆盖已保存配置）")
    sub = p.add_subparsers(dest="cmd")
    sub.add_parser("snapshot", help="一次快照（自动两次采样算 CPU/网络/进程即时占用）")
    h = sub.add_parser("history", help="历史采样"); h.add_argument("--samples", type=int, default=5)
    h.add_argument("--interval", type=float, default=0.5)
    h.add_argument("--export", help="把本次历史导出到文件"); h.add_argument("--format", choices=["json", "csv"], default="csv")
    h.add_argument("--append-file", help="把本次采样追加落盘到 JSONL（跨运行回看）")
    hs = sub.add_parser("history-summary", help="汇总落盘历史 JSONL（avg/max/p95/持续告警）")
    hs.add_argument("path"); hs.add_argument("--limit", type=int, default=0)
    sub.add_parser("sensors", help="电池/温度传感器（无则诚实标注）")
    pr = sub.add_parser("processes", help="进程列表")
    pr.add_argument("--sort", choices=["cpu", "cpu_pct", "mem", "name", "pid", "threads"], default="mem")
    pr.add_argument("--filter", default=""); pr.add_argument("--limit", type=int, default=20)
    pr.add_argument("--tree", action="store_true", help="按父子关系树形显示")
    pr.add_argument("--aggregate", action="store_true", help="同名进程聚合排行")
    top = sub.add_parser("top", help="资源 Top 榜（同名聚合，两次采样算即时 CPU%%）")
    top.add_argument("--sort", choices=["cpu_pct", "mem", "cpu", "count"], default="cpu_pct")
    top.add_argument("--limit", type=int, default=10)
    ds = sub.add_parser("disk-scan", help="只读扫描目录里的大目录/大文件（不删不改）")
    ds.add_argument("path", nargs="?", default=str(Path.home()))
    ds.add_argument("--limit", type=int, default=10)
    cp = sub.add_parser("compare", help="对比两个导出的快照 JSON")
    cp.add_argument("old"); cp.add_argument("new")
    cf = sub.add_parser("config", help="查看/保存告警阈值配置")
    cf.add_argument("--set", default="", help="如 cpu=80,mem=85（保存后 GUI/CLI 共用）")
    e = sub.add_parser("export", help="导出快照"); e.add_argument("path")
    e.add_argument("--format", choices=["json", "csv"], default="json")
    sub.add_parser("demo", help="端到端演示：快照+健康分+Top榜+历史+进程+告警")
    return p

def _thresholds(args):
    merged = dict(load_config(args.data_dir)["thresholds"])
    merged.update(parse_thresholds(args.thresholds))
    return merged or None

def _twice_sampled_snapshot(monitor, wait=0.3):
    monitor.sample()          # 第一次采样建立基线
    time.sleep(wait)
    return monitor.snapshot()  # 第二次才有 CPU/网络/进程即时占用

def print_snapshot(snap):
    uptime = snap.get("uptime")
    print(f"⏰ {snap['time']}  平台 {snap['platform']}  CPU {snap['cpu_count']} 核"
          + (f"  已运行 {uptime['human']}" if uptime else ""))
    health = snap.get("health") or {}
    if health.get("score") is not None:
        print(f"💚 健康分 {health['score']}（{health['grade']}）瓶颈 {health['bottleneck']} "
              f"{health.get('bottleneck_percent')}%；" + "；".join(health["reasons"]))
    cpu = snap["cpu_percent"]
    print(f"🖥 CPU 占用: {cpu if cpu is not None else '采样中'}%  loadavg: {snap['loadavg']}")
    if snap["per_core"]:
        print("   每核: " + "  ".join(f"{k}={v}%" for k, v in snap["per_core"].items()))
    mem = snap["memory"]
    print(f"🧠 内存: {human_bytes(mem['used'])} / {human_bytes(mem['total'])}（{mem['percent']}%）来源 {mem['source']}")
    if mem.get("swap_total"):
        print(f"   Swap: {mem.get('swap_percent')}%（{human_bytes(mem['swap_total'] - mem['swap_free'])} / {human_bytes(mem['swap_total'])}）")
    for d in snap["disks"]:
        print(f"💾 磁盘 {d['path']}: {human_bytes(d['used'])} / {human_bytes(d['total'])}（{d['percent']}%）")
    for name, r in snap["net_rates"].items():
        if name != "lo":
            print(f"🌐 网卡 {name}: ↓{human_bytes(r['rx_bps'])}/s ↑{human_bytes(r['tx_bps'])}/s")
    sensors = snap.get("sensors") or {}
    for b in sensors.get("batteries", []):
        print(f"🔋 电池 {b['name']}: {b['capacity_percent']}% {b['status']}")
    for t in sensors.get("temperatures", []):
        print(f"🌡 {t['name']}: {t['celsius']}°C")
    if sensors and not sensors.get("supported"):
        print(f"🔋 传感器: {sensors['note']}")
    gpu = snap["gpu"]
    if gpu["supported"]:
        for g in gpu["gpus"]:
            print(f"🎮 GPU {g['name']}: {g['util_percent']}% 显存 {g['mem_used_mib']}/{g['mem_total_mib']} MiB")
    else:
        print(f"🎮 GPU: {gpu['note']}")
    if snap.get("top_processes"):
        print(f"🏆 内存 Top（同名聚合，共 {snap.get('process_count')} 个进程）: "
              + "；".join(f"{g['name']}×{g['count']} {human_bytes(g['rss_bytes'])}"
                          for g in snap["top_processes"]))
    if snap["alerts"]:
        for a in snap["alerts"]:
            print(f"⚠ [{a['level']}] 告警: {a['message']}")
    else:
        print("✅ 无告警")
    for note in snap["notes"]:
        print(f"ℹ {note}")

def print_processes(procs, tree=False):
    print(f"{'PID':>7}  {'进程名':<28} {'状态':<4} {'内存RSS':>10} {'内存%':>6} {'CPU即时%':>8} {'CPU秒':>9} 线程")
    for p in procs:
        name = ("  " * p.get("depth", 0) + p["name"]) if tree else p["name"]
        cpu_pct = p.get("cpu_percent")
        print(f"{p['pid']:>7}  {name[:28]:<28} {p['state']:<4} "
              f"{human_bytes(p['rss_bytes']):>10} {p.get('mem_percent', 0):>6} "
              f"{(str(cpu_pct) if cpu_pct is not None else '—'):>8} {p['cpu_seconds']:>9} {p['threads']}")

def print_aggregate(groups):
    print(f"{'进程名':<24} {'个数':>4} {'内存RSS':>10} {'内存%':>6} {'CPU即时%':>8} {'CPU秒':>9} 线程")
    for g in groups:
        print(f"{g['name'][:24]:<24} {g['count']:>4} {human_bytes(g['rss_bytes']):>10} "
              f"{g['mem_percent']:>6} {g['cpu_percent']:>8} {g['cpu_seconds']:>9} {g['threads']}")

def _sampled_processes(wait=0.4):
    """两次采样，返回带即时 CPU% 的全部进程。"""
    first = list_processes(limit=0)
    time.sleep(wait)
    second = list_processes(limit=0)
    return annotate_process_cpu(first, second, wait)

def main(argv=None):
    args = build_parser().parse_args(argv)
    if not args.cmd and not args.cli:
        from .gui import run_gui
        return run_gui(args.data_dir)
    try:
        monitor = Monitor(thresholds=_thresholds(args))
        if args.cmd == "snapshot":
            print_snapshot(_twice_sampled_snapshot(monitor))
        elif args.cmd == "history":
            history = monitor.collect_history(args.samples, args.interval)
            for h in history:
                print(f"{h['time']}  CPU={str(h['cpu_percent']) + '%' if h['cpu_percent'] is not None else '采样中'}  内存={h['memory']['percent']}%  load={h['loadavg']}  告警={len(h.get('alerts') or [])}")
            if args.export:
                print("已导出历史", export_history(history, args.export, args.format))
            if args.append_file:
                print("已追加落盘", append_history_jsonl(args.append_file, history),
                      f"（{len(history)} 条）")
            print("本次汇总:", history_summary(history, _thresholds(args)))
        elif args.cmd == "history-summary":
            samples = load_history_jsonl(args.path, args.limit)
            print(f"历史 {len(samples)} 条", history_summary(samples, _thresholds(args)))
        elif args.cmd == "sensors":
            s = sensors_info()
            for b in s["batteries"]:
                print(f"🔋 电池 {b['name']}: {b['capacity_percent']}% {b['status']}")
            for t in s["temperatures"]:
                print(f"🌡 {t['name']}: {t['celsius']}°C")
            if not s["supported"]:
                print(s["note"])
        elif args.cmd == "processes":
            procs = _sampled_processes()
            if args.filter:
                procs = [p for p in procs if args.filter.lower() in p["name"].lower()]
            if not procs:
                print("进程列表为空（非 Linux 平台未支持，或过滤无结果）")
            elif args.aggregate:
                print_aggregate(aggregate_processes(procs, sort_by=args.sort
                                if args.sort in ("mem", "cpu", "cpu_pct", "name") else "mem",
                                limit=args.limit))
            elif args.tree:
                print_processes(process_tree(procs)[:args.limit] if args.limit else process_tree(procs), tree=True)
            else:
                keys = {"mem": lambda p: -p["rss_bytes"], "cpu": lambda p: -p["cpu_seconds"],
                        "cpu_pct": lambda p: -(p.get("cpu_percent") or 0),
                        "threads": lambda p: -p["threads"],
                        "name": lambda p: p["name"].lower(), "pid": lambda p: p["pid"]}
                print_processes(sorted(procs, key=keys[args.sort])[:args.limit] if args.limit else sorted(procs, key=keys[args.sort]))
        elif args.cmd == "top":
            procs = _sampled_processes()
            if procs:
                print(f"🏆 资源 Top 榜（同名聚合，按 {args.sort}；CPU即时% 100=占满一核）")
                print_aggregate(aggregate_processes(procs, sort_by=args.sort, limit=args.limit))
            else:
                print("进程列表为空（非 Linux 平台未支持）")
        elif args.cmd == "disk-scan":
            result = scan_large_dirs(args.path, limit=args.limit)
            print(f"🔍 只读扫描 {result['root']}（{result['scanned_files']} 个文件，跳过 {result['skipped']}）{result['note']}")
            print("大目录（按直接子目录汇总）:")
            for d in result["dirs"]:
                print(f"  {human_bytes(d['bytes']):>10}  {d['path']}")
            print("大文件:")
            for f in result["files"]:
                print(f"  {human_bytes(f['bytes']):>10}  {f['path']}")
        elif args.cmd == "compare":
            old = json.loads(Path(args.old).read_text(encoding="utf-8"))
            new = json.loads(Path(args.new).read_text(encoding="utf-8"))
            diff = compare_snapshots(old, new)
            print(f"对比 {diff['old_time']} → {diff['new_time']}")
            print(f"CPU占用变化 {diff['cpu_percent_delta']} 个百分点；内存占用变化 {diff['mem_percent_delta']} 个百分点")
            for path, delta in diff["disk_percent_delta"].items():
                print(f"磁盘 {path} 占用变化 {delta} 个百分点")
            print("新增进程:", "；".join(f"{p['name']}({p['pid']}) {human_bytes(p['rss_bytes'])}" for p in diff["processes_added"]) or "无")
            print("消失进程:", "；".join(f"{p['name']}({p['pid']}) {human_bytes(p['rss_bytes'])}" for p in diff["processes_removed"]) or "无")
            print("内存变化最大:")
            for c in diff["processes_changed"]:
                sign = "+" if c["rss_delta_bytes"] >= 0 else "-"
                print(f"  {c['name']}({c['pid']}) 内存 {sign}{human_bytes(abs(c['rss_delta_bytes']))}，CPU秒 +{c['cpu_seconds_delta']}")
        elif args.cmd == "config":
            if args.set:
                merged = dict(load_config(args.data_dir)["thresholds"])
                merged.update(parse_thresholds(args.set))
                print("已保存阈值配置到", save_config({"thresholds": merged}, args.data_dir), merged)
            else:
                print("当前已保存阈值:", load_config(args.data_dir)["thresholds"] or "（无，用默认 cpu/mem/disk/swap=90）")
        elif args.cmd == "export":
            snap = _twice_sampled_snapshot(monitor)
            print("已导出", export_snapshot(snap, args.path, args.format))
        elif args.cmd == "demo":
            print("=== 快照 ===")
            print_snapshot(_twice_sampled_snapshot(monitor))
            print("\n=== 资源 Top 榜（同名聚合，按即时 CPU%）===")
            print_aggregate(aggregate_processes(_sampled_processes(), sort_by="cpu_pct", limit=8))
            print("\n=== 历史采样 4 次 ===")
            for h in monitor.collect_history(4, 0.2):
                print(f"{h['time']}  CPU={str(h['cpu_percent']) + '%' if h['cpu_percent'] is not None else '采样中'}  内存={h['memory']['percent']}%")
            print("\n=== 进程 Top 8（按内存，带即时 CPU%）===")
            procs = sorted(_sampled_processes(), key=lambda p: -p["rss_bytes"])[:8]
            print_processes(procs)
            print("\n演示完成 ✅")
        else:
            build_parser().print_help()
    except (ValueError, OSError) as e:
        print(f"错误: {e}", file=sys.stderr); return 1
    return 0

if __name__ == "__main__":
    raise SystemExit(main())
