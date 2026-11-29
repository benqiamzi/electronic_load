# V1.1 连接与角色切换验证

2026-11-28，DRPD 复刻板枚举为 COM15。`*IDN?` 确认固件为 1.0.0-beta.1。COM1 和 COM2 为虚拟端口，本轮未枚举到电子负载 CDC。

| 操作 | 结果 |
| --- | --- |
| SINK 空载读数 | VBUS 5.10–5.13 V，120 个 IBUS 样本均为 0.00 A |
| 切换 OBSERVER | 角色回读 OBSERVER，Attach 为 ATTACHED，VBUS 状态 ENABLED，测量与被动捕获同步运行 |
| 被动捕获排空 | 保存 46 条记录，停止后捕获 OFF，队列为 0 |
| 台架电压上升 | 第 41 帧请求第 2 个 PDO（9 V），第 43 帧 Accept、第 45 帧 PS_RDY |
| 恢复 SINK | 由于本轮确认的条件为受管理的 5 V 输入，恢复原角色。稳定读回 PE_SNK_READY、协商 5000 mV、实测 5.11 V 和 0.00 A。捕获保持 OFF |

自动化测试覆盖意外断开后的读数清理、端口重连、进入 OBSERVER 后继续被动捕获及跳过 SINK 查询。真实物理拔插和双设备并行留待对应台架验证。 [波形及数据](P4_MEASUREMENT_VALIDATION.md)
