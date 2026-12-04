# V1.1 设备状态与 OBSERVER

设备连接页在断开期间自动更新端口列表，用户选定 USB CDC 端口后使用 `*IDN?` 校验身份。设备状态页显示角色、Attach、捕获开关、队列深度、最近通信时间和错误状态。SINK 模式显示协议引擎和 EPR 状态，OBSERVER 模式下设备只执行通用状态和测量查询。

设备连接后，可在工具栏「模式」中切换 OBSERVER 和 SINK。确认后，角色命令与捕获查询共用同一个 CDC 队列，应用分别读回 `BUS:CC:ROLE?` 和 `BUS:VBUS:STAT?`。固件会保存角色设置。

复刻固件在 OBSERVER 模式请求打开 DUT 和 USDS 两路 VBUS，由外部 Source 和 Sink 自行协商。SINK 模式请求关闭 USDS VBUS，由 DRPD 恢复协商。VBUS 回读是保护管理器状态，实机导通可通过电流和报文证据交叉核对。 [实测记录](P4_CONNECTION_VALIDATION.md)
