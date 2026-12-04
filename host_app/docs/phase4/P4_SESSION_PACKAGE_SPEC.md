# DRPD 完整会话包 v1

`.drpd-session` 是包含一个历史会话的 ZIP 文件。文件列表固定。

| 文件 | 内容 |
| --- | --- |
| `manifest.json` | 格式 `electronic-load-drpd-session`、版本 1、软件与固件版本、设备身份、会话 ID、开始/结束/导出时间、报文/采样/标注计数、原始文件 SHA-256、成员长度与摘要 |
| `capture/raw.drpd` | 原生 .drpd v1 单会话记录，保留原始载荷、来源、排序及捕获周期 |
| `telemetry/samples.csv` | UTF-8 CSV，包含设备微秒时间、主机接收时间、VBUS/IBUS、四路 CC、参考信号和累计量 |
| `annotations/annotations.json` | 标注数组，各元素含正整数帧号、布尔标记和 UTF-8 备注 |
| `metadata/device.json` | 会话 ID 和设备元数据，如固件、设备身份、端口及捕获周期 |

历史库快照在同一 SQLite 读取事务中获取。早期历史或尚在捕获的快照可能没有结束时间，清单中的 `ended_at` 为 `null`。旧历史缺少设备身份时使用空字符串。导出以原子写入发布并重新读取验证，原生 `.drpd` 仍可独立回放。

导入校验成员清单、版本、各文件的长度和 SHA-256，再校验单会话边界、数据类型和计数。应用只读取指定 ZIP 成员，原始捕获、采样、标注与索引在同一个 SQLite 事务内恢复。遇到已有会话 ID 时返回冲突，保留原数据。

展开大小限制为原始捕获 2 GiB、模拟 CSV 512 MiB、标注 32 MiB、清单与元数据各 1 MiB。原始捕获与模拟 CSV 均按流处理。
