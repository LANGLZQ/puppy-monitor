"""小狗任务管理器核心：只读监控 CPU/内存/磁盘/网络/进程/历史/告警。

Linux 读 /proc 真数据；Windows/macOS 降级（os.times/loadavg/disk_usage），
并在快照 notes 里诚实标注。纯标准库，不依赖 psutil。只读，不结束进程。
只学同类软件思路（见 RESEARCH.md），代码全部自己写。
"""
import csv, io, json, os, platform, shutil, subprocess, time
from collections import deque
from pathlib import Path

def default_data_dir():
    return Path.home() / ".puppy-monitor"

IS_LINUX = platform.system() == "Linux"
VERSION = "1.2.0"

# ---------- 纯解析函数（可测） ----------
def parse_proc_stat(text):
    """返回 {cpu: [user,nice,system,idle,...], cpu0: [...]}。"""
    result = {}
    for line in text.splitlines():
        parts = line.split()
        if parts and (parts[0] == "cpu" or (parts[0].startswith("cpu") and parts[0][3:].isdigit())):
            result[parts[0]] = [int(x) for x in parts[1:]]
    return result

def cpu_percent(prev, cur):
    """两次 /proc/stat 采样算占用率 %。idle+iowait 为空闲。"""
    def totals(vals):
        idle = vals[3] + (vals[4] if len(vals) > 4 else 0)
        return sum(vals), idle
    total_prev, idle_prev = totals(prev)
    total_cur, idle_cur = totals(cur)
    delta_total, delta_idle = total_cur - total_prev, idle_cur - idle_prev
    if delta_total <= 0:
        return 0.0
    return round(max(0.0, min(100.0, (1 - delta_idle / delta_total) * 100)), 1)

def parse_meminfo(text):
    info = {}
    for line in text.splitlines():
        if ":" in line:
            key, rest = line.split(":", 1)
            parts = rest.split()
            if parts and parts[0].isdigit():
                info[key.strip()] = int(parts[0]) * 1024  # kB -> bytes
    return info

def parse_net_dev(text):
    """返回 {网卡: {rx_bytes, tx_bytes}}。"""
    result = {}
    for line in text.splitlines():
        if ":" not in line:
            continue
        name, rest = line.split(":", 1)
        fields = rest.split()
        if len(fields) >= 16 and fields[0].isdigit():
            result[name.strip()] = {"rx_bytes": int(fields[0]), "tx_bytes": int(fields[8])}
    return result

def net_rates(prev, cur, seconds):
    """两次采样算每网卡收发速率 B/s（排除 lo 回环汇总时由调用方决定）。"""
    rates = {}
    if seconds <= 0:
        return rates
    for name, vals in cur.items():
        if name in prev:
            rates[name] = {
                "rx_bps": round(max(0, vals["rx_bytes"] - prev[name]["rx_bytes"]) / seconds, 1),
                "tx_bps": round(max(0, vals["tx_bytes"] - prev[name]["tx_bytes"]) / seconds, 1)}
    return rates

def parse_process_stat(text):
    """解析 /proc/<pid>/stat。comm 可能含空格/括号，用最后一个 ')' 切分。"""
    lparen, rparen = text.find("("), text.rfind(")")
    if lparen < 0 or rparen < 0:
        raise ValueError("进程 stat 格式异常")
    pid = int(text[:lparen].strip())
    name = text[lparen + 1:rparen]
    rest = text[rparen + 2:].split()  # rest[0]=state(field3)
    return {"pid": pid, "name": name, "state": rest[0], "ppid": int(rest[1]),
            "cpu_time_ticks": int(rest[11]) + int(rest[12]),  # utime+stime
            "threads": int(rest[17])}

def parse_nvidia_smi_csv(text):
    """解析 nvidia-smi --query-gpu=name,utilization.gpu,memory.used,memory.total --format=csv,noheader,nounits"""
    gpus = []
    for line in text.strip().splitlines():
        parts = [p.strip() for p in line.split(",")]
        if len(parts) >= 4:
            try:
                gpus.append({"name": parts[0], "util_percent": float(parts[1]),
                             "mem_used_mib": float(parts[2]), "mem_total_mib": float(parts[3])})
            except ValueError:
                continue
    return gpus

def human_bytes(n):
    n = float(n)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if abs(n) < 1024 or unit == "TB":
            return f"{n:.1f} {unit}"
        n /= 1024

# ---------- 采集 ----------
def read_cpu_times():
    if IS_LINUX:
        try:
            return parse_proc_stat(Path("/proc/stat").read_text())
        except OSError:
            return {}
    return {}

def memory_info():
    if IS_LINUX:
        try:
            info = parse_meminfo(Path("/proc/meminfo").read_text())
            total = info.get("MemTotal", 0)
            available = info.get("MemAvailable", info.get("MemFree", 0))
            used = max(0, total - available)
            return {"total": total, "available": available, "used": used,
                    "percent": round(used / total * 100, 1) if total else 0.0,
                    "swap_total": info.get("SwapTotal", 0),
                    "swap_free": info.get("SwapFree", 0),
                    "swap_percent": round((info.get("SwapTotal", 0) - info.get("SwapFree", 0))
                                          / info["SwapTotal"] * 100, 1) if info.get("SwapTotal") else 0.0,
                    "source": "/proc/meminfo"}
        except OSError:
            pass
    return {"total": 0, "available": 0, "used": 0, "percent": 0.0,
            "source": "不支持（非 Linux 无标准库内存接口，未引入 psutil）"}

def disk_info(paths=None):
    if paths is None:
        paths = ["/"] if IS_LINUX else [os.path.abspath(os.sep)]
        home = str(Path.home())
        if home not in paths:
            paths.append(home)
    disks, seen = [], set()
    for p in paths:
        try:
            usage = shutil.disk_usage(p)
        except OSError:
            continue
        key = (usage.total, usage.used)
        if key in seen:  # 同一文件系统只报一次
            continue
        seen.add(key)
        disks.append({"path": p, "total": usage.total, "used": usage.used,
                      "free": usage.free,
                      "percent": round(usage.used / usage.total * 100, 1) if usage.total else 0.0})
    return disks

def read_net():
    if IS_LINUX:
        try:
            return parse_net_dev(Path("/proc/net/dev").read_text())
        except OSError:
            return {}
    return {}

def list_processes(sort_by="mem", keyword="", limit=50):
    """Linux 读 /proc；非 Linux 返回空列表（调用方看 notes 说明）。"""
    if not IS_LINUX:
        return []
    page_size = os.sysconf("SC_PAGE_SIZE") if hasattr(os, "sysconf") else 4096
    clock_ticks = os.sysconf("SC_CLK_TCK") if hasattr(os, "sysconf") else 100
    procs = []
    for entry in Path("/proc").iterdir():
        if not entry.name.isdigit():
            continue
        try:
            proc = parse_process_stat((entry / "stat").read_text())
            statm = (entry / "statm").read_text().split()
            proc["rss_bytes"] = int(statm[1]) * page_size if len(statm) > 1 else 0
        except (OSError, ValueError, IndexError):
            continue  # 进程刚退出等情况跳过
        proc["cpu_seconds"] = round(proc.pop("cpu_time_ticks") / clock_ticks, 2)
        proc["cpu_percent"] = None  # 即时占用需两次采样，由 Monitor/annotate 填充
        if keyword and keyword.lower() not in proc["name"].lower():
            continue
        procs.append(proc)
    total_mem = memory_info().get("total", 0)
    for proc in procs:
        proc["mem_percent"] = round(proc["rss_bytes"] / total_mem * 100, 2) if total_mem else 0.0
    keys = {"mem": lambda p: -p["rss_bytes"], "cpu": lambda p: -p["cpu_seconds"],
            "cpu_pct": lambda p: -(p.get("cpu_percent") or 0),
            "threads": lambda p: -p["threads"],
            "name": lambda p: p["name"].lower(), "pid": lambda p: p["pid"]}
    procs.sort(key=keys.get(sort_by, keys["mem"]))
    return procs[:limit] if limit else procs

def gpu_info():
    exe = shutil.which("nvidia-smi")
    if not exe:
        return {"supported": False, "gpus": [],
                "note": "未检测到 nvidia-smi，GPU 监控未支持（无 NVIDIA 显卡或驱动未装）"}
    try:
        out = subprocess.run([exe, "--query-gpu=name,utilization.gpu,memory.used,memory.total",
                              "--format=csv,noheader,nounits"],
                             capture_output=True, text=True, timeout=5)
        gpus = parse_nvidia_smi_csv(out.stdout)
        return {"supported": bool(gpus), "gpus": gpus,
                "note": "" if gpus else "nvidia-smi 无输出"}
    except (OSError, subprocess.TimeoutExpired) as e:
        return {"supported": False, "gpus": [], "note": f"nvidia-smi 调用失败: {e}"}

DEFAULT_THRESHOLDS = {"cpu": 90.0, "mem": 90.0, "disk": 90.0, "swap": 90.0}

def validate_thresholds(thresholds):
    """校验阈值字典：只接受已知指标、0-100 数值，防配置注入/写坏。"""
    out = {}
    for key, value in (thresholds or {}).items():
        if key not in DEFAULT_THRESHOLDS:
            raise ValueError(f"未知告警指标: {key}（支持 {','.join(DEFAULT_THRESHOLDS)}）")
        try:
            v = float(value)
        except (TypeError, ValueError):
            raise ValueError(f"阈值 {key} 不是数字: {value!r}")
        if not 0 <= v <= 100:
            raise ValueError(f"阈值 {key} 必须在 0-100 之间: {v}")
        out[key] = v
    return out

def parse_thresholds(text):
    """解析 'cpu=80,mem=85' 形式的阈值配置（CLI/GUI 共用）。"""
    if not text:
        return {}
    result = {}
    for part in str(text).split(","):
        part = part.strip()
        if not part:
            continue
        if "=" not in part:
            raise ValueError(f"阈值格式应为 指标=数值，如 cpu=80，收到: {part}")
        key, value = part.split("=", 1)
        result[key.strip().lower()] = value.strip()
    return validate_thresholds(result)

def load_config(data_dir=None):
    """读持久化配置（目前仅告警阈值）；文件损坏/非法时回退默认，不崩。"""
    path = Path(data_dir or default_data_dir()) / "config.json"
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return {"thresholds": validate_thresholds(data.get("thresholds") or {})}
    except (OSError, ValueError, AttributeError):
        return {"thresholds": {}}

def save_config(config, data_dir=None):
    path = Path(data_dir or default_data_dir()) / "config.json"
    clean = {"thresholds": validate_thresholds((config or {}).get("thresholds") or {})}
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(clean, ensure_ascii=False, indent=2), encoding="utf-8")
    return str(path)

def check_alerts(snapshot, thresholds=None):
    """阈值告警：cpu/mem/disk/swap 超阈值告警；超阈值+5 个百分点升级为严重。"""
    th = dict(DEFAULT_THRESHOLDS)
    th.update(validate_thresholds(thresholds))
    alerts = []
    def add(metric, value, label):
        if value is not None and value >= th[metric]:
            level = "严重" if value >= min(100.0, th[metric] + 5) else "警告"
            alerts.append({"level": level, "metric": metric, "value": value,
                           "threshold": th[metric],
                           "message": f"{label} {value}% ≥ 阈值 {th[metric]}%"})
    add("cpu", snapshot.get("cpu_percent"), "CPU 占用")
    mem = snapshot.get("memory") or {}
    add("mem", mem.get("percent"), "内存占用")
    if mem.get("swap_total"):
        add("swap", mem.get("swap_percent"), "Swap 占用")
    for d in snapshot.get("disks") or []:
        if d["percent"] >= th["disk"]:
            level = "严重" if d["percent"] >= min(100.0, th["disk"] + 5) else "警告"
            alerts.append({"level": level, "metric": "disk", "value": d["percent"],
                           "threshold": th["disk"],
                           "message": f"磁盘 {d['path']} 占用 {d['percent']}% ≥ 阈值 {th['disk']}%"})
    return alerts

def health_summary(snapshot):
    """一句话健康分（学 Glances 分级变色/Netdata 健康概览）：0-100，指出瓶颈指标。"""
    metrics = {}
    if snapshot.get("cpu_percent") is not None:
        metrics["cpu"] = snapshot["cpu_percent"]
    mem = snapshot.get("memory") or {}
    if mem.get("percent") is not None:
        metrics["mem"] = mem["percent"]
    if mem.get("swap_total"):
        metrics["swap"] = mem.get("swap_percent", 0.0)
    for d in snapshot.get("disks") or []:
        metrics[f"disk:{d['path']}"] = d["percent"]
    if not metrics:
        return {"score": None, "grade": "未知", "bottleneck": None,
                "reasons": ["无可用指标（平台降级）"]}
    score = 100.0
    reasons = []
    for name, value in metrics.items():
        if value >= 90:
            score -= 25; reasons.append(f"{name} {value}% 严重偏高")
        elif value >= 75:
            score -= 12; reasons.append(f"{name} {value}% 偏高")
        elif value >= 60:
            score -= 5
    score = max(0, round(score))
    grade = "良好" if score >= 85 else ("注意" if score >= 60 else "告警")
    bottleneck = max(metrics, key=metrics.get)
    return {"score": score, "grade": grade, "bottleneck": bottleneck,
            "bottleneck_percent": metrics[bottleneck],
            "reasons": reasons or ["各指标均在正常范围"]}

def annotate_process_cpu(prev_procs, cur_procs, elapsed_seconds):
    """两次采样算每进程即时 CPU%（100%=占满一核，多核可超 100，htop 口径）。
    prev_procs: {pid: cpu_seconds} 或进程列表。原地填充 cur 的 cpu_percent 并返回。"""
    if isinstance(prev_procs, (list, tuple)):
        prev_map = {p["pid"]: p.get("cpu_seconds", 0) for p in prev_procs}
    else:
        prev_map = dict(prev_procs or {})
    for proc in cur_procs:
        if elapsed_seconds and elapsed_seconds > 0 and proc["pid"] in prev_map:
            delta = max(0.0, proc.get("cpu_seconds", 0) - prev_map[proc["pid"]])
            proc["cpu_percent"] = round(delta / elapsed_seconds * 100, 1)
        else:
            proc.setdefault("cpu_percent", None)
    return cur_procs

def aggregate_processes(procs, sort_by="mem", limit=10):
    """同名进程聚合 Top 榜（浏览器几十个子进程合并看，学任务管理器进程组）。"""
    groups = {}
    for p in procs:
        g = groups.setdefault(p["name"], {"name": p["name"], "count": 0, "pids": [],
                                           "rss_bytes": 0, "cpu_seconds": 0.0,
                                           "cpu_percent": 0.0, "mem_percent": 0.0,
                                           "threads": 0})
        g["count"] += 1; g["pids"].append(p["pid"])
        g["rss_bytes"] += p.get("rss_bytes", 0)
        g["cpu_seconds"] = round(g["cpu_seconds"] + p.get("cpu_seconds", 0), 2)
        g["cpu_percent"] = round(g["cpu_percent"] + (p.get("cpu_percent") or 0), 1)
        g["mem_percent"] = round(g["mem_percent"] + p.get("mem_percent", 0), 2)
        g["threads"] += p.get("threads", 0)
    keys = {"mem": lambda g: -g["rss_bytes"], "cpu": lambda g: -g["cpu_seconds"],
            "cpu_pct": lambda g: -g["cpu_percent"], "count": lambda g: -g["count"],
            "name": lambda g: g["name"].lower()}
    ranked = sorted(groups.values(), key=keys.get(sort_by, keys["mem"]))
    return ranked[:limit] if limit else ranked

def process_tree(procs):
    """按 ppid 建进程树并拍平（带 depth），学 htop 树视图；孤儿进程挂根级，防环。"""
    by_pid = {p["pid"]: p for p in procs}
    children = {}
    roots = []
    for p in procs:
        ppid = p.get("ppid", 0)
        if ppid in by_pid and ppid != p["pid"]:
            children.setdefault(ppid, []).append(p)
        else:
            roots.append(p)
    flat, seen = [], set()
    def walk(proc, depth):
        if proc["pid"] in seen or depth > 64:
            return
        seen.add(proc["pid"])
        flat.append({**proc, "depth": depth})
        for child in sorted(children.get(proc["pid"], []), key=lambda c: c["pid"]):
            walk(child, depth + 1)
    for root in sorted(roots, key=lambda r: r["pid"]):
        walk(root, 0)
    for p in procs:  # 环里没走到的也别丢
        if p["pid"] not in seen:
            flat.append({**p, "depth": 0})
    return flat

def parse_uptime(text):
    """解析 /proc/uptime 首字段（秒）→ {seconds, human}。"""
    try:
        seconds = int(float(text.split()[0]))
    except (IndexError, ValueError):
        return None
    days, rem = divmod(seconds, 86400)
    hours, rem = divmod(rem, 3600)
    minutes = rem // 60
    human = (f"{days}天" if days else "") + f"{hours}小时{minutes}分"
    return {"seconds": seconds, "human": human}

def uptime_info():
    if IS_LINUX:
        try:
            return parse_uptime(Path("/proc/uptime").read_text())
        except OSError:
            return None
    return None

def scan_large_dirs(root, limit=10, max_entries=200000):
    """只读扫描大目录/大文件（学磁盘占用分析类工具）：不跟随符号链接、
    不删不改、条目数封顶防卡死；无权限目录跳过并计数。"""
    root_path = Path(root).expanduser()
    if not root_path.is_dir():
        raise ValueError(f"不是存在的目录: {root}")
    dir_sizes, largest_files = {}, []
    scanned_files = skipped = 0
    truncated = False
    for dirpath, dirnames, filenames in os.walk(root_path, followlinks=False):
        dirnames[:] = [d for d in dirnames
                       if not os.path.islink(os.path.join(dirpath, d))]
        for name in filenames:
            if scanned_files >= max_entries:
                truncated = True
                break
            fpath = os.path.join(dirpath, name)
            try:
                if os.path.islink(fpath):
                    continue
                size = os.path.getsize(fpath)
            except OSError:
                skipped += 1
                continue
            scanned_files += 1
            largest_files.append({"path": fpath, "bytes": size})
            # 累加到 root 下的每一层祖先目录（只记 root 的直接子目录层级总量）
            rel = os.path.relpath(dirpath, root_path)
            top = root_path if rel == "." else root_path / rel.split(os.sep)[0]
            dir_sizes[str(top)] = dir_sizes.get(str(top), 0) + size
        if truncated:
            break
    largest_files.sort(key=lambda f: -f["bytes"])
    dirs = [{"path": k, "bytes": v} for k, v in
            sorted(dir_sizes.items(), key=lambda kv: -kv[1])]
    return {"root": str(root_path), "dirs": dirs[:limit] if limit else dirs,
            "files": largest_files[:limit] if limit else largest_files,
            "scanned_files": scanned_files, "skipped": skipped,
            "truncated": truncated,
            "note": "只读扫描，未跟随符号链接" + ("；达到条目上限已截断，结果不完整" if truncated else "")}

def _delta(old, new):
    if old is None or new is None:
        return None
    return round(new - old, 1)

def compare_snapshots(old, new):
    """两次快照对比：指标涨跌 + 进程新增/消失/内存变化 Top（事后定位卡顿元凶）。"""
    def proc_map(snap):
        return {(p["pid"], p["name"]): p for p in snap.get("processes") or []}
    old_p, new_p = proc_map(old), proc_map(new)
    added = [new_p[k] for k in new_p.keys() - old_p.keys()]
    removed = [old_p[k] for k in old_p.keys() - new_p.keys()]
    changed = []
    for k in old_p.keys() & new_p.keys():
        rss_delta = new_p[k].get("rss_bytes", 0) - old_p[k].get("rss_bytes", 0)
        if rss_delta:
            changed.append({"pid": k[0], "name": k[1], "rss_delta_bytes": rss_delta,
                            "cpu_seconds_delta": round(
                                new_p[k].get("cpu_seconds", 0) - old_p[k].get("cpu_seconds", 0), 2)})
    changed.sort(key=lambda c: -abs(c["rss_delta_bytes"]))
    old_disks = {d["path"]: d["percent"] for d in old.get("disks") or []}
    return {
        "old_time": old.get("time"), "new_time": new.get("time"),
        "cpu_percent_delta": _delta(old.get("cpu_percent"), new.get("cpu_percent")),
        "mem_percent_delta": _delta((old.get("memory") or {}).get("percent"),
                                    (new.get("memory") or {}).get("percent")),
        "disk_percent_delta": {d["path"]: _delta(old_disks.get(d["path"]), d["percent"])
                               for d in new.get("disks") or []},
        "processes_added": sorted(added, key=lambda p: -p.get("rss_bytes", 0))[:10],
        "processes_removed": sorted(removed, key=lambda p: -p.get("rss_bytes", 0))[:10],
        "processes_changed": changed[:10],
    }

def sensors_info(sys_root="/sys"):
    """电池/温度传感器（学 btop/bottom/Glances sensors）：读 /sys，无则诚实标注不支持。"""
    root = Path(sys_root); batteries, temps = [], []
    try:
        for d in sorted((root / "class" / "power_supply").iterdir()):
            try:
                if (d / "type").read_text().strip() != "Battery":
                    continue
                cap = (d / "capacity").read_text().strip()
                batteries.append({"name": d.name, "capacity_percent": float(cap),
                                  "status": (d / "status").read_text().strip()
                                  if (d / "status").exists() else ""})
            except (OSError, ValueError):
                continue
    except OSError:
        pass
    try:
        for d in sorted((root / "class" / "thermal").glob("thermal_zone*")):
            try:
                temps.append({"name": (d / "type").read_text().strip() or d.name,
                              "celsius": round(int((d / "temp").read_text().strip()) / 1000, 1)})
            except (OSError, ValueError):
                continue
    except OSError:
        pass
    return {"batteries": batteries, "temperatures": temps,
            "supported": bool(batteries or temps),
            "note": "" if (batteries or temps) else "未检测到电池/温度传感器（虚拟机/台式机常见），未支持"}

def append_history_jsonl(path, samples):
    """历史落盘（学 atop/zenith 跨运行回看）：追加 JSONL，坏行读取时跳过。"""
    p = Path(path); p.parent.mkdir(parents=True, exist_ok=True)
    with p.open("a", encoding="utf-8") as f:
        for s in samples:
            f.write(json.dumps(s, ensure_ascii=False) + "\n")
    return str(p)

def load_history_jsonl(path, limit=0):
    p = Path(path)
    if not p.exists():
        return []
    out = []
    for line in p.read_text(encoding="utf-8").splitlines():
        try:
            item = json.loads(line)
        except ValueError:
            continue
        if isinstance(item, dict):
            out.append(item)
    return out[-limit:] if limit else out

def _percentile(vals, q):
    if not vals:
        return None
    s = sorted(vals); i = min(len(s) - 1, max(0, int(round(q * (len(s) - 1)))))
    return round(s[i], 1)

def history_summary(samples, thresholds=None):
    """历史汇总：CPU/内存 avg/max/p95 + 告警数 + 持续超阈值片段（防瞬时尖峰误报）。"""
    th = dict(DEFAULT_THRESHOLDS); th.update(validate_thresholds(thresholds))
    def series(key, getter):
        return [v for v in (getter(s) for s in samples) if isinstance(v, (int, float))]
    cpu = series("cpu", lambda s: s.get("cpu_percent"))
    mem = series("mem", lambda s: (s.get("memory") or {}).get("percent"))
    def stat(vals):
        return {"avg": round(sum(vals) / len(vals), 1) if vals else None,
                "max": max(vals) if vals else None, "p95": _percentile(vals, 0.95),
                "samples": len(vals)}
    sustained = []
    for metric, vals, getter in (("cpu", cpu, lambda s: s.get("cpu_percent")),
                                 ("mem", mem, lambda s: (s.get("memory") or {}).get("percent"))):
        run = 0
        for s in samples:
            v = getter(s)
            run = run + 1 if isinstance(v, (int, float)) and v >= th[metric] else 0
            if run == 3:
                sustained.append({"metric": metric, "threshold": th[metric],
                                  "since": s.get("time", ""), "consecutive": 3})
    return {"count": len(samples), "cpu": stat(cpu), "mem": stat(mem),
            "alerts": sum(len(s.get("alerts") or []) for s in samples),
            "sustained_alerts": sustained,
            "from": samples[0].get("time", "") if samples else "",
            "to": samples[-1].get("time", "") if samples else ""}

class Monitor:
    """有状态监控器：保存上次采样算 CPU/网络速率，历史环形缓冲。"""
    def __init__(self, history_size=120, thresholds=None):
        self.history = deque(maxlen=history_size)
        self.thresholds = thresholds
        self._prev_cpu, self._prev_net, self._prev_time = None, None, None
        self._prev_procs, self._prev_proc_time = {}, None

    def snapshot(self, process_limit=10):
        now = time.time()
        notes = []
        cpu_times = read_cpu_times()
        cpu_pct, per_core = None, {}
        if cpu_times and self._prev_cpu:
            if "cpu" in cpu_times and "cpu" in self._prev_cpu:
                cpu_pct = cpu_percent(self._prev_cpu["cpu"], cpu_times["cpu"])
            for name in sorted(cpu_times):
                if name != "cpu" and name in self._prev_cpu:
                    per_core[name] = cpu_percent(self._prev_cpu[name], cpu_times[name])
        elif not IS_LINUX:
            notes.append("非 Linux：CPU 占用无标准库接口，降级为负载均值 loadavg（若可用）")
        net = read_net()
        rates = {}
        if net and self._prev_net and self._prev_time:
            rates = net_rates(self._prev_net, net, now - self._prev_time)
        elif not IS_LINUX:
            notes.append("非 Linux：网络速率未支持（无 /proc/net/dev）")
        self._prev_cpu, self._prev_net, self._prev_time = cpu_times, net, now
        loadavg = None
        try:
            loadavg = [round(x, 2) for x in os.getloadavg()]
        except (OSError, AttributeError):
            notes.append("loadavg 不可用（此平台不支持）")
        mem = memory_info()
        if mem.get("source", "").startswith("不支持"):
            notes.append("内存：" + mem["source"])
        if not IS_LINUX:
            notes.append("进程列表：非 Linux 未支持（不依赖 psutil）")
        all_procs = list_processes(limit=0)
        if self._prev_proc_time:
            annotate_process_cpu(self._prev_procs, all_procs, now - self._prev_proc_time)
        self._prev_procs = {p["pid"]: p["cpu_seconds"] for p in all_procs}
        self._prev_proc_time = now
        shown = sorted(all_procs, key=lambda p: -p["rss_bytes"])
        snap = {"time": time.strftime("%Y-%m-%d %H:%M:%S"),
                "platform": platform.system(), "uptime": uptime_info(),
                "cpu_percent": cpu_pct, "per_core": per_core,
                "cpu_count": os.cpu_count(), "loadavg": loadavg,
                "memory": mem, "disks": disk_info(),
                "net_rates": rates,
                "processes": shown[:process_limit] if process_limit else shown,
                "process_count": len(all_procs),
                "top_processes": aggregate_processes(all_procs, sort_by="mem", limit=5),
                "gpu": gpu_info(), "sensors": sensors_info(), "notes": notes}
        snap["alerts"] = check_alerts(snap, self.thresholds)
        snap["health"] = health_summary(snap)
        return snap

    def sample(self, process_limit=0):
        """采样一次并写入历史环形缓冲（历史只存指标，不存进程表）。"""
        snap = self.snapshot(process_limit=process_limit)
        self.history.append({k: snap[k] for k in
                             ("time", "cpu_percent", "per_core", "loadavg", "memory",
                              "disks", "net_rates", "alerts")})
        return snap

    def collect_history(self, samples=5, interval=0.2):
        for i in range(samples):
            self.sample()
            if i < samples - 1:
                time.sleep(interval)
        return list(self.history)[-samples:]  # 只返回本次采的，不含之前的基线

def export_snapshot(snapshot, path, fmt="json"):
    p = Path(path); p.parent.mkdir(parents=True, exist_ok=True)
    if fmt == "json":
        p.write_text(json.dumps(snapshot, ensure_ascii=False, indent=2), encoding="utf-8")
    elif fmt == "csv":
        buf = io.StringIO(); writer = csv.writer(buf)
        writer.writerow(["指标", "值"])
        writer.writerow(["时间", snapshot.get("time", "")])
        writer.writerow(["CPU占用%", snapshot.get("cpu_percent")])
        mem = snapshot.get("memory") or {}
        writer.writerow(["内存占用%", mem.get("percent")])
        writer.writerow(["内存已用", human_bytes(mem.get("used", 0))])
        writer.writerow(["内存总量", human_bytes(mem.get("total", 0))])
        for d in snapshot.get("disks") or []:
            writer.writerow([f"磁盘 {d['path']} 占用%", d["percent"]])
        writer.writerow([])
        health = snapshot.get("health") or {}
        writer.writerow(["健康分", health.get("score"), health.get("grade")])
        writer.writerow([])
        writer.writerow(["PID", "进程名", "状态", "内存RSS", "内存%", "CPU即时%", "CPU秒", "线程"])
        for proc in snapshot.get("processes") or []:
            writer.writerow([proc["pid"], proc["name"], proc["state"],
                             human_bytes(proc["rss_bytes"]), proc.get("mem_percent"),
                             proc.get("cpu_percent"), proc["cpu_seconds"], proc["threads"]])
        p.write_text(buf.getvalue(), encoding="utf-8-sig")  # BOM 让 Excel 正确读中文
    else:
        raise ValueError(f"未知导出格式: {fmt}（支持 json/csv）")
    return str(p)

def export_history(history, path, fmt="json"):
    p = Path(path); p.parent.mkdir(parents=True, exist_ok=True)
    if fmt == "json":
        p.write_text(json.dumps(history, ensure_ascii=False, indent=2), encoding="utf-8")
    elif fmt == "csv":
        buf = io.StringIO(); writer = csv.writer(buf)
        writer.writerow(["时间", "CPU占用%", "内存占用%", "Swap占用%", "磁盘最高占用%",
                         "网络下载B/s", "网络上传B/s", "load1", "告警数"])
        for h in history:
            rates = {k: v for k, v in (h.get("net_rates") or {}).items() if k != "lo"}
            writer.writerow([h.get("time"), h.get("cpu_percent"),
                             (h.get("memory") or {}).get("percent"),
                             (h.get("memory") or {}).get("swap_percent"),
                             max([d["percent"] for d in h.get("disks") or []], default=None),
                             round(sum(v["rx_bps"] for v in rates.values()), 1),
                             round(sum(v["tx_bps"] for v in rates.values()), 1),
                             (h.get("loadavg") or [None])[0],
                             len(h.get("alerts") or [])])
        p.write_text(buf.getvalue(), encoding="utf-8-sig")
    else:
        raise ValueError(f"未知导出格式: {fmt}（支持 json/csv）")
    return str(p)
