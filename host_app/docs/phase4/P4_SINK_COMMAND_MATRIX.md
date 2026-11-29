# V1.1 Sink 命令复核

本地复刻固件证据为 `lib/app/scpi.yaml`、`lib/app/app_scpi_sink.cpp` 和 `lib/logic/sink/`。2026-11-28 在 COM15 的 1.0.0-beta.1 上以 SINK/ATTACHED 进行只读验证。

| 命令或类型 | 参数及单位 | 实机证据 |
| --- | --- | --- |
| `SINK:PDO:COUNT?` | 无参数，返回 Source PDO 数量 | 7 |
| `SINK:PDO? index` | 0 基索引，返回类型与 V、A、W，部分响应有尾逗号 | 5 个 Fixed 与 2 个 SPR PPS |
| `SINK:STATUS:PDO?` | 无参数，已协商 PDO 类型及其单位字段 | FIXED，5 V、3 A |
| `SINK:STATUS:VOLTAGE?` / `SINK:STATUS:CURRENT?` | 无参数，返回 mV / mA | 5000 / 3000 |
| `SINK:STATUS:ERROR?` | 无参数，返回错误码 | 0 |
| `SINK:REQUEST:STATUS?` | 无参数，结果、0 基索引、mV、mA | `ACCEPTED,0,5000,3000` 为当前已有状态 |
| `SINK:EPR:EN?` | 无参数，EPR 允许配置 | ON，实测 Source 列表无 EPR 档位 |
| `SINK:PDO index,voltage_mv,current_ma` | 0 基索引和整数 mV/mA。Fixed 电流步进 10 mA。PPS 为 20 mV、50 mA。SPR AVS 为 100 mV、50 mA，按 15 V 分段校验电流。上位机要求明确的正电流值 | 模拟串口验证，主动写入待台架验证 |
| `SYST:ERR?` / `SYST:TIMESTAMP?` | 查询 SCPI 错误队列，或读取与捕获相同的设备微秒时间用于关联报文 | 命令与单位已复核固件源码 |
| SPR AVS / EPR AVS | SPR AVS 分别报告 15 V 及 20 V 电流范围，EPR AVS 报告范围及功率上限 | 复核源码字段，当前 Source 未通告 |

PDO 可选范围由每次 Source Capabilities 决定，实时电压、电流继续使用独立的 `MEAS:ALL?`。 [PDO选择页面](P4_SINK_CONTROL.md)
