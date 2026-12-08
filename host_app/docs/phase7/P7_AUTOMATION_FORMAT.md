# 综合自动测试方案与报告格式

方案为 UTF-8 JSON，大小上限 64 KiB。首版接受固定 5 V 或 9 V 合约，电子负载和 DRPD 型号须与设备标识匹配。执行器读回现有合约，从综合测试工作区运行方案。 [固定 5 V 空载示例](../../electronic_load_gui/examples/fixed-5v-no-load.json) · [100 mA 仿真示例](../../electronic_load_gui/examples/fixed-5v-cc-simulation.json)

| 字段 | 含义 |
| --- | --- |
| `version`、`name`、`mode` | 当前版本 `1`，显示名称，模式 `no_load` 或 `cc`。 |
| `devices` | `load_model` 与 `drpd_model` 匹配仪表标识中的型号。 |
| `contract` | `voltage_v` 指定固定标称电压，`minimum_current_a` 指定最低合约电流。 |
| `limits` | `voltage_v`、`current_a`、`power_w` 是测量上限，`off_current_a` 是待机电流上限，`max_on_s` 是单次输出的最长时间，`max_age_s` 是双机采样时效。 |
| `steps` | 3–32 条顺序执行的步骤。每步提供唯一 `id`、`action`、`timeout_s`、`parameters`。第一步须为 `read_contract`，并须含协议和测量验证。 |

| 动作 | 参数 | 通过证据 |
| --- | --- | --- |
| `read_contract` | 空对象 | 当前固定合约的电压、电流读回符合方案。 |
| `source_capabilities` | 空对象 | 以固件请求编号、协议载荷、方向、设备时间区间和会话帧号关联本次 `Source_Capabilities`。 |
| `measure` | `window_s`、`samples`、`voltage_tolerance_v`、`current_tolerance_a` | 双机各自连续样本的数量、时长、时效和实测值达标，随后再次确认合约。 |
| `set_current` | `amps` | 输入关闭时读回请求值。仅用于 `cc`。 |
| `set_input` | `enabled` | 启用前复核合约，关闭后验证输入读回及新的待机电流样本。仅用于 `cc`。 |

带载仿真覆盖设流、读回、启用、稳定窗口与关断。实机访问层目前开放固定合约空载测量和验证关闭操作。连接中断时，报告区分已确认关闭和未确认。已关闭需同时取得 `INP?` 关闭读回和之后的待机电流。实测量以仪表原始读数参与判定，综合页面的显示校准单独留痕。

## SQLite 与会话包

数据库从版本 1 自动升级至版本 2。`automation_runs` 保存运行状态、方案及 SHA-256、仪表版本、会话 ID 和最终关断状态。`automation_events` 以运行 ID 和序号为主键，保存请求关联编号、读回、采样引用及判定。采样引用对应会话内序号，协议证据使用 DRPD 子会话 ID 和帧号。应用退出时仍在运行的记录会在历史恢复或下次运行时标记为 `INTERRUPTED`，关断状态为未确认。

已有综合会话继续使用 `.itest-session` 版本 1。报告同目录的完整会话包包含原始采集，报告附会话包 SHA-256。采集异常导致归档不完整时，可在综合历史及 SQLite 中查看已提交记录。报告会注明会话包无法生成。

## 重新生成历史报告

从 `host_app` 目录运行以下命令。第一个命令列出运行 ID，第二个导出指定运行的证据与报告。

```powershell
python -m electronic_load_gui.services.automation_journal <综合库路径>
python -m electronic_load_gui.services.automation_journal <综合库路径> --run <运行ID> --output <目录>
```
