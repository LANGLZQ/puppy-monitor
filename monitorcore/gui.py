"""小狗任务管理器 GUI：指标卡 + Canvas 历史曲线 + 进程表 + 告警区，定时刷新。只读。"""
import threading
import tkinter as tk
from pathlib import Path
from tkinter import filedialog, messagebox, ttk
from .core import (Monitor, aggregate_processes, annotate_process_cpu,
                   export_history, human_bytes, list_processes, load_config,
                   parse_thresholds, save_config, scan_large_dirs)

COLORS = {"bg": "#f6f8f7", "panel": "#ffffff", "accent": "#2e9e6b",
          "accent_dark": "#237a52", "text": "#22302a", "muted": "#6b7a72",
          "border": "#d8e2dc", "warn": "#c0392b", "cpu_line": "#2e9e6b",
          "mem_line": "#3a7bd5"}

def build_app(root, data_dir=None, refresh_ms=1500):
    root.title("🐶 小狗任务管理器（只读）")
    root.geometry("1040x720")
    root.minsize(860, 560)
    root.configure(bg=COLORS["bg"])
    monitor = Monitor(history_size=60, thresholds=load_config(data_dir)['thresholds'] or None)
    prev_procs = {}  # pid -> cpu_seconds，算进程即时 CPU%
    monitor.sample()  # 基线采样，之后才有 CPU 速率

    status = tk.Label(root, text="监控中…", bg=COLORS["bg"], fg=COLORS["muted"], anchor="w")
    status.pack(side="bottom", fill="x", padx=8, pady=4)

    cards = tk.Frame(root, bg=COLORS["bg"]); cards.pack(fill="x", padx=8, pady=8)
    card_vars = {}
    for key, label in [("cpu", "🖥 CPU"), ("mem", "🧠 内存"), ("disk", "💾 磁盘"), ("net", "🌐 网络"), ("health", "💚 健康分")]:
        frame = tk.Frame(cards, bg=COLORS["panel"], highlightbackground=COLORS["border"],
                         highlightthickness=1)
        frame.pack(side="left", fill="x", expand=True, padx=4)
        tk.Label(frame, text=label, bg=COLORS["panel"], fg=COLORS["muted"]).pack(anchor="w", padx=8, pady=(6, 0))
        var = tk.StringVar(value="—")
        tk.Label(frame, textvariable=var, bg=COLORS["panel"], fg=COLORS["text"],
                 font=("", 14, "bold")).pack(anchor="w", padx=8, pady=(0, 6))
        card_vars[key] = var

    chart_frame = tk.Frame(root, bg=COLORS["panel"], highlightbackground=COLORS["border"],
                           highlightthickness=1)
    chart_frame.pack(fill="x", padx=8)
    tk.Label(chart_frame, text="📈 历史曲线（绿=CPU% 蓝=内存%）", bg=COLORS["panel"],
             fg=COLORS["text"], font=("", 11, "bold")).pack(anchor="w", padx=8, pady=4)
    canvas = tk.Canvas(chart_frame, height=140, bg=COLORS["panel"], highlightthickness=0)
    canvas.pack(fill="x", padx=8, pady=(0, 8))

    alert_var = tk.StringVar(value="✅ 无告警")
    tk.Label(root, textvariable=alert_var, bg=COLORS["bg"], fg=COLORS["warn"],
             anchor="w").pack(fill="x", padx=12, pady=4)

    proc_frame = tk.Frame(root, bg=COLORS["panel"], highlightbackground=COLORS["border"],
                          highlightthickness=1)
    proc_frame.pack(fill="both", expand=True, padx=8, pady=(0, 8))
    tk.Label(proc_frame, text="🧾 进程（只读不结束进程；CPU即时% 100=占满一核）", bg=COLORS["panel"],
             fg=COLORS["text"], font=("", 11, "bold")).pack(anchor="w", padx=8, pady=4)
    controls = tk.Frame(proc_frame, bg=COLORS["panel"]); controls.pack(fill="x", padx=8, pady=(0, 6))
    tk.Label(controls, text="🔍 搜索", bg=COLORS["panel"], fg=COLORS["muted"]).pack(side="left")
    search_var = tk.StringVar()
    tk.Entry(controls, textvariable=search_var, width=16).pack(side="left", padx=(2, 10))
    tk.Label(controls, text="排序", bg=COLORS["panel"], fg=COLORS["muted"]).pack(side="left")
    sort_var = tk.StringVar(value="mem")
    ttk.Combobox(controls, textvariable=sort_var, width=10, state="readonly",
                 values=["mem", "cpu_pct", "cpu", "name", "threads"]).pack(side="left", padx=(2, 10))
    aggregate_var = tk.BooleanVar(value=False)
    tk.Checkbutton(controls, text="同名聚合 Top 榜", variable=aggregate_var,
                   bg=COLORS["panel"], fg=COLORS["text"],
                   activebackground=COLORS["panel"]).pack(side="left", padx=(0, 10))
    tk.Label(controls, text="告警阈值", bg=COLORS["panel"], fg=COLORS["muted"]).pack(side="left")
    saved = load_config(data_dir)["thresholds"]
    threshold_var = tk.StringVar(value=",".join(f"{k}={v:g}" for k, v in saved.items()))
    tk.Entry(controls, textvariable=threshold_var, width=20).pack(side="left", padx=(2, 4))

    def apply_thresholds():
        try:
            parsed = parse_thresholds(threshold_var.get())
        except ValueError as e:
            messagebox.showerror("阈值格式错误", f"{e}\n示例：cpu=80,mem=85,disk=90")
            return
        monitor.thresholds = parsed or None
        save_config({"thresholds": parsed}, data_dir)
        status.config(text=f"告警阈值已保存：{parsed or '默认 90%'}")

    def export_hist():
        path = filedialog.asksaveasfilename(defaultextension=".csv",
                                            filetypes=[("CSV", "*.csv"), ("JSON", "*.json")])
        if path:
            fmt = "json" if path.endswith(".json") else "csv"
            export_history(list(monitor.history), path, fmt)
            status.config(text=f"历史已导出：{path}")

    def scan_disk():
        scan_btn.config(state="disabled", text="扫描中…")
        def work():
            try:
                result = scan_large_dirs(str(Path.home()), limit=8)
                lines = [f"只读扫描 {result['root']}（{result['scanned_files']} 个文件）", "", "大目录:"]
                lines += [f"{human_bytes(d['bytes'])}  {d['path']}" for d in result["dirs"]]
                lines += ["", "大文件:"]
                lines += [f"{human_bytes(f['bytes'])}  {f['path']}" for f in result["files"]]
                text = "\n".join(lines)
            except (ValueError, OSError) as e:
                text = f"扫描失败：{e}"
            root.after(0, lambda: (messagebox.showinfo("磁盘大目录（只读）", text),
                                   scan_btn.config(state="normal", text="🔍 扫描大目录")))
        threading.Thread(target=work, daemon=True).start()

    tk.Button(controls, text="应用并保存", command=apply_thresholds,
              bg=COLORS["accent"], fg="#ffffff", relief="flat").pack(side="left", padx=(0, 10))
    scan_btn = tk.Button(controls, text="🔍 扫描大目录", command=scan_disk,
                         bg=COLORS["panel"], fg=COLORS["accent_dark"], relief="groove")
    scan_btn.pack(side="left", padx=(0, 6))
    tk.Button(controls, text="导出历史", command=export_hist,
              bg=COLORS["panel"], fg=COLORS["accent_dark"], relief="groove").pack(side="left")
    tree = ttk.Treeview(proc_frame, columns=("pid", "name", "state", "rss", "mem_pct", "cpu_pct", "cpu", "threads"),
                        show="headings", height=12)
    for col, text, width in [("pid", "PID/个数", 80), ("name", "进程名", 240), ("state", "状态", 60),
                             ("rss", "内存RSS", 110), ("mem_pct", "内存%", 70),
                             ("cpu_pct", "CPU即时%", 90), ("cpu", "CPU秒", 90), ("threads", "线程", 60)]:
        tree.heading(col, text=text); tree.column(col, width=width)
    tree.pack(fill="both", expand=True, padx=8, pady=(0, 8))

    def draw_chart():
        canvas.delete("all")
        w = max(canvas.winfo_width(), 200); h = 140
        canvas.create_line(0, h - 10, w, h - 10, fill=COLORS["border"])
        history = list(monitor.history)
        for key, color in [("cpu_percent", COLORS["cpu_line"]), (None, COLORS["mem_line"])]:
            points = []
            for i, item in enumerate(history):
                value = item["cpu_percent"] if key else item["memory"]["percent"]
                if value is None:
                    continue
                x = 10 + i * max(1, (w - 20) // max(1, monitor.history.maxlen - 1))
                y = h - 10 - (value / 100.0) * (h - 30)
                points.extend([x, y])
            if len(points) >= 4:
                canvas.create_line(*points, fill=color, width=2)

    def refresh():
        snap = monitor.sample()
        cpu = snap["cpu_percent"]
        card_vars["cpu"].set(f"{cpu}%" if cpu is not None else "采样中")
        mem = snap["memory"]
        card_vars["mem"].set(f"{mem['percent']}%  {human_bytes(mem['used'])}/{human_bytes(mem['total'])}")
        if snap["disks"]:
            d = snap["disks"][0]
            card_vars["disk"].set(f"{d['percent']}%  {human_bytes(d['free'])} 可用")
        rates = {k: v for k, v in snap["net_rates"].items() if k != "lo"}
        if rates:
            rx = sum(v["rx_bps"] for v in rates.values())
            tx = sum(v["tx_bps"] for v in rates.values())
            card_vars["net"].set(f"↓{human_bytes(rx)}/s ↑{human_bytes(tx)}/s")
        else:
            card_vars["net"].set("—")
        health = snap.get("health") or {}
        card_vars["health"].set(f"{health['score']} {health['grade']}"
                                if health.get("score") is not None else "—")
        alert_var.set("⚠ " + "；".join(f"[{a['level']}] {a['message']}" for a in snap["alerts"])
                      if snap["alerts"] else "✅ 无告警")
        procs = list_processes(limit=0)
        annotate_process_cpu(prev_procs, procs, refresh_ms / 1000)
        prev_procs.clear()
        prev_procs.update({p["pid"]: p["cpu_seconds"] for p in procs})
        keyword = search_var.get().strip().lower()
        if keyword:
            procs = [p for p in procs if keyword in p["name"].lower()]
        for row in tree.get_children():
            tree.delete(row)
        if aggregate_var.get():
            sort_key = sort_var.get() if sort_var.get() in ("mem", "cpu", "cpu_pct", "name") else "mem"
            for g in aggregate_processes(procs, sort_by=sort_key, limit=20):
                tree.insert("", "end", values=(f"×{g['count']}", g["name"], "—",
                                               human_bytes(g["rss_bytes"]), g["mem_percent"],
                                               g["cpu_percent"], g["cpu_seconds"], g["threads"]))
        else:
            keys = {"mem": lambda p: -p["rss_bytes"], "cpu": lambda p: -p["cpu_seconds"],
                    "cpu_pct": lambda p: -(p.get("cpu_percent") or 0),
                    "threads": lambda p: -p["threads"], "name": lambda p: p["name"].lower()}
            for p in sorted(procs, key=keys.get(sort_var.get(), keys["mem"]))[:20]:
                tree.insert("", "end", values=(p["pid"], p["name"], p["state"],
                                               human_bytes(p["rss_bytes"]), p.get("mem_percent", 0),
                                               p.get("cpu_percent") if p.get("cpu_percent") is not None else "—",
                                               p["cpu_seconds"], p["threads"]))
        draw_chart()
        status.config(text=f"更新于 {snap['time']} · 每 {refresh_ms // 1000} 秒刷新 · "
                           + ("；".join(snap["notes"]) or "数据来源 /proc"))
        root.after(refresh_ms, refresh)

    root.after(300, refresh)
    return monitor

def run_gui(data_dir=None):
    root = tk.Tk()
    build_app(root, data_dir)
    root.mainloop()
    return 0
