# V1.1 测量验证

2026-11-28 在用户确认的电池受管理输入台架上测试 COM15。初始 SINK 模式读取 5.10–5.13 V，IBUS 回读 0.00 A。切到 OBSERVER 后记录约 20 秒，包括 37 组模拟采样和 46 条被动捕获记录。

| 项目 | DRPD 实测 |
| --- | --- |
| OBSERVER 全程电压范围 | 0.00–9.10 V，包含接续过程 |
| OBSERVER 全程电流范围 | 0.00–1.27 A |
| 最后一个 OBSERVER 样本 | 9.01 V、1.10 A、9.91 W、6 mAh、38 mWh |
| 协商证据 | 第 41 帧请求 9 V，随后收到 Accept 和 PS_RDY |
| 恢复原角色后 | SINK、5.11 V、0.00 A，捕获 OFF |

测试产物保存在仓库本机 `tmp/p4-observer-20261128-094837/`，包含 `measurements.csv`、`waveforms.png` 和 `capture.drpd`。9 V 档位来自下游协商，发现超出本轮 5 V 条件后已恢复 SINK。参考仪器的多点误差、CC 通道映射和累计量清零仍待实测。
