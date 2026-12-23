# 更新日志

## v1.2.0
- 历史落盘与汇总：history --append-file 追加 JSONL 跨运行回看（学 atop/zenith），history-summary 给 CPU/内存 avg/max/p95、告警总数与持续超阈值片段（连续 3 次，防瞬时尖峰误报）；坏行跳过。
- 电池/温度传感器：读 /sys power_supply/thermal（学 btop/bottom/Glances sensors），sensors 命令与快照展示；无传感器诚实标注未支持。仍只读，不结束进程。
- 测试 24 → 28 个，全过；CLI 自我使用（sensors/history 落盘/summary/snapshot/demo）与 Xvfb GUI 启动冒烟通过。
## v1.1.0
- 进程即时 CPU%（两次采样，100%=占满一核）+ 内存% + 父 pid；同名聚合资源 Top 榜（`top` 命令/GUI 开关）与进程树视图（`processes --tree`）。
- 健康分（0-100 + 分级 + 瓶颈指标）与系统已运行时间，GUI 新增健康分指标卡。
- 告警阈值可配并持久化（`--thresholds` / `config --set` / GUI 设置，CLI 与 GUI 共用），新增 Swap 告警与「警告/严重」两级。
- 磁盘大目录/大文件只读扫描（`disk-scan` / GUI 按钮）：不跟随符号链接、不删不改、条目封顶防卡死。
- 快照对比（`compare`）：指标涨跌 + 新增/消失进程 + 内存变化 Top；历史导出增强（Swap/磁盘/网络/告警数列）与 `history --export`。
- GUI 进程区新增搜索框、排序下拉、聚合开关、阈值设置、扫描大目录、导出历史；保持只读，不结束进程。
- 新增 11 个单元测试（共 24 个），调研见 RESEARCH.md 本轮节。

## v1.0.0
- 小狗任务管理器首版：只读系统监控：CPU/内存/磁盘/网络/进程/历史曲线/告警（无广告）。
- 本地优先、无广告无会员无弹窗、纯标准库 + tkinter 中文界面。
- 含 CLI 子命令、demo 演示与单元测试；调研与短板见 RESEARCH.md。
