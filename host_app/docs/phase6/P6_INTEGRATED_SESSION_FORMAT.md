# 综合测试会话格式和恢复规则

综合测试使用应用本地数据目录的 `integrated-tests.sqlite3`。会话 ID 为 32 位小写十六进制字符串。`sessions` 保存会话状态、时间、设备信息、显示校准和写入统计。`events` 保存两类原始采样、PD 和系统事件，按相对主机单调时间及序号建立索引。`captures` 在完成会话时归档原始 DRPD 子会话包，提供独立于 USB PD 历史库的回放和导出。

实时写入使用容量为 4,096 的队列和独立线程。SQLite 以批次提交，已经提交的记录在重启后可读。获取写入锁时会识别上次中断的活动会话，保留最后成功序号和已提交条数，并标记为失败。进程退出前仍在内存中的条数不可从 SQLite 推断。故障发生在归档或校验期间时，数据仍可从历史查看，完整会话需要确认捕获排空并成功冻结 DRPD 子会话。

## `.itest-session` VERSION 1

ZIP 容器固定包含下列文件。`manifest.json` 的 `format` 为 `electronic-load-integrated-session`，`version` 为 `1`，`timebase` 为 `relative_monotonic_ns`。

| 文件 | 字段与用途 |
| --- | --- |
| `manifest.json` | `session` 包含会话 ID、名称、起止 UTC、持续纳秒、状态、设备和显示校准元数据、子会话 ID 和写入统计。`files` 保存其余四个成员的字节数和 SHA-256，`counts` 保存 CSV 和 JSONL 的条数。 |
| `load/measurements.csv` | `sequence`、`offset_ns`、`timestamp_utc`、`device_timestamp_us`，以及原始负载电压、电流、功率、左右温度。缺少设备时间时字段为空。 |
| `usb_pd/telemetry.csv` | 同样的时间字段，加上 DRPD VBUS、IBUS、CC、参考量和累计量。 |
| `usb_pd/session.drpd-session` | 原有 `.drpd-session` VERSION 1 子会话，包含原始捕获、捕获期间样本和标注。 |
| `events/timeline.jsonl` | 一行一个状态、系统或协议事件。协议事件保留子会话 ID、帧号和原始字节用于独立核对。结束事件包含捕获排空及队列计数。 |

包内记录按写入序号排列。回放按会话相对时间和序号显示，UTC 可独立查看。回放读取当前可见范围的原始点，并使用会话记录的电子负载显示增益。包文件中的数据保持原始值。

导出使用临时文件和原子替换。导入核对版本、成员、摘要、序号、计数和原始帧后执行事务。相同会话 ID 且数据一致时保留已有会话，内容冲突时提示。取消或校验失败会保留原会话库状态。 [原有 DRPD 会话格式](../phase4/P4_SESSION_PACKAGE_SPEC.md)

在已安装上位机依赖的环境下，从 `host_app` 运行校验器。

```powershell
python tests/check_integrated_session.py "<会话文件.itest-session>"
```
