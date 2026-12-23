# 🐶 小狗任务管理器 (puppy-monitor) v1.2.0

只读系统监控：仪表盘指标卡、历史曲线、进程表、资源 Top 榜、阈值告警、快照导出与对比、磁盘大目录扫描。无广告、无会员、无弹窗，纯标准库 + tkinter，不依赖 psutil。**只读监控，不结束进程**（更安全）。

## 功能
- CPU：Linux 读 /proc/stat 两次采样算总占用与每核占用；非 Linux 降级 loadavg 并标注；显示系统已运行时间
- 内存：/proc/meminfo（总量/可用/占用率/Swap 占用率）；非 Linux 诚实标注未支持
- 磁盘：shutil.disk_usage 各路径占用；**大目录/大文件只读扫描**（不跟随符号链接、不删不改、条目封顶防卡死）
- 网络：/proc/net/dev 两次采样算各网卡收发速率
- 进程：/proc 读 pid/父 pid/名称/状态/RSS/内存%/线程数；**即时 CPU%**（两次采样，100%=占满一核）、
  搜索过滤、按 mem/cpu_pct/cpu/name/pid/threads 排序、**同名聚合 Top 榜**（浏览器子进程合并看）、**进程树**视图
- 健康分：0-100 分 + 良好/注意/告警分级 + 瓶颈指标一句话说明
- 告警：CPU/内存/磁盘/Swap **阈值可配并持久化**（CLI/GUI 共用同一配置），超阈值+5 个百分点升级为「严重」
- 历史曲线数据：环形缓冲采样，GUI Canvas 绘制 CPU/内存曲线；历史可导出 CSV/JSON
  （含 Swap/磁盘最高/网络收发/告警数列）
- 快照导出 JSON/CSV；**两个快照对比**（指标涨跌 + 新增/消失进程 + 内存变化 Top）
- **历史落盘与汇总（v1.2）**：`history --append-file` 追加 JSONL，`history-summary` 给 avg/max/p95 与持续超阈值片段
- **电池/温度传感器（v1.2）**：读 /sys，无传感器诚实标注
- GPU 可选 nvidia-smi 解析（无则诚实标注未支持）
- GUI：指标卡（含健康分）+ 曲线 + 进程搜索/排序/聚合开关 + 阈值设置保存 + 扫描大目录 + 导出历史

## 用法
```bash
python puppy_monitor.py             # 开 GUI 仪表盘（定时刷新）
python puppy_monitor.py demo        # 快照+健康分+Top榜+历史+进程演示
python puppy_monitor.py snapshot
python puppy_monitor.py --thresholds cpu=80,mem=85 snapshot   # 本次阈值
python puppy_monitor.py config --set cpu=80,mem=85            # 保存阈值（GUI/CLI 共用）
python puppy_monitor.py top --sort cpu_pct --limit 10         # 资源 Top 榜（同名聚合）
python puppy_monitor.py processes --sort cpu_pct --filter python
python puppy_monitor.py processes --tree --limit 30            # 进程树
python puppy_monitor.py processes --aggregate --sort mem       # 同名聚合
python puppy_monitor.py disk-scan ~/Downloads --limit 10      # 只读扫大目录/大文件
python puppy_monitor.py history --samples 10 --interval 1 --export hist.csv
python puppy_monitor.py export snap.json          # 或 --format csv
python puppy_monitor.py compare old.json new.json # 快照对比
python puppy_monitor.py history --samples 10 --append-file hist.jsonl && python puppy_monitor.py history-summary hist.jsonl
python puppy_monitor.py sensors                    # 电池/温度
```

## 测试
```bash
python -m unittest discover -s tests -v   # 28 个测试
```

## 诚实短板（v1.2）
无 SMART/功耗；温度/电池仅 Linux /sys 有传感器时可读；历史落盘为手动追加 JSONL（非后台守护分层存储）；无异常检测 ML、
不结束进程（只读）；进程即时 CPU% 需两次采样，刚启动的进程首帧为「—」；
大目录扫描按直接子目录汇总、条目封顶 20 万（截断会标注）；Windows/macOS 部分指标降级。详见 RESEARCH.md。
