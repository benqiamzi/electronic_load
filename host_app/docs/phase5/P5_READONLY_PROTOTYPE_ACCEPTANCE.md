# 综合测试只读原型阶段验收记录

开发分支为 `codex/p5-readonly-prototype`。在 `codex/p4-core-completion` 的现有工作树上建立分支，保留已有的上位机和固件改动。改造前在该工作树运行 196 项上位机测试，全部通过。

## 接口复核

| 数据或状态 | 公开入口 | 发射位置与用途 |
| --- | --- | --- |
| 电子负载测量 | `ElectronicLoadDevice.measurements_updated(MeasurementSnapshot)` | GUI 线程收到 `MEAS:ALL?` 回读时采集主机单调时间与 UTC。原型保存原始电压、电流、功率与温度。 |
| 电子负载连接和状态 | `connection_changed(bool, str)`、`identity_changed(str)`、`status_updated(DeviceStatus)`、`error_occurred(str)` | GUI 线程。用于设备元数据、状态变化和异常记录。 |
| DRPD 连续模拟量 | `DeviceService.telemetry_sampled(AnalogSample)` | `TelemetryService` 在线程内解包时采集主机时钟，门面在 GUI 线程发射。捕获内样本仍由原工作区消费，原型只订阅连续入口。 |
| DRPD 报文 | `DeviceService.batch_ready(tuple[AnalysisEvent, ...], int)` | `CaptureService` 在工作线程为每条入站记录采集主机时钟。原型通过门面记录原始字节、设备时间、捕获会话、帧号和批次。 |
| DRPD 状态 | `DeviceService.changed(DeviceState)`、`error(str)` | 通过门面观察捕获状态、会话 ID 和 `capture_drained`。后者在捕获 OFF、设备队列为零且批次确认完成后随 `idle` 发布。 |
| 写入状态 | `IntegratedTestController.changed()`、`recording_finished()` | GUI 线程读取记录器计数。记录器专用线程负责文件和 SHA-256，队列上限为 4,096 条等待写入的事件。 |

## 双机数据流

```mermaid
flowchart LR
    L[电子负载设备] --> I[综合测试只读控制器]
    D[DRPD 捕获与模拟量工作线程] --> F[DeviceService]
    F --> I
    F --> P[USB PD 原工作区]
    P -->|唯一批次确认| D
    I --> U[实时测量、联合波形与事件]
    I --> Q[有界写入队列]
    Q --> R[记录器线程]
    R --> S[会话 CSV、JSONL 和清单]
```

## 捕获停止和批次确认

```mermaid
sequenceDiagram
    actor User as 操作者
    participant PD as USB PD 原工作区
    participant Capture as CaptureService
    participant Integrated as 综合测试控制器
    participant Recorder as 写入线程
    User->>PD: 停止捕获
    PD->>Capture: 停止并读回 OFF
    Capture->>Capture: 读取剩余设备队列
    par 原工作区处理
        Capture-->>PD: 发布最后一批报文
        PD-->>Capture: 确认批次
    and 综合记录
        Capture-->>Integrated: 提供同一批报文
        Integrated->>Recorder: 将报文加入写入队列
    end
    Capture->>Capture: 确认设备队列为零且无待确认批次
    Capture-->>Integrated: 发布已排空状态
    User->>Integrated: 结束记录
    Integrated->>Recorder: 记录排空证据并请求结束
    Recorder->>Recorder: 写完队列、关闭文件、生成 SHA-256 清单
    Recorder-->>Integrated: 完成
```

## 软件验证

- 改造后全量上位机回归通过 205 项，包含新增的 9 项原型测试。
- 端到端用模拟 DRPD 串口执行捕获与停止。向捕获器注入仅在 OFF 命令后出现的最后一批报文，检查原工作区逐批确认一次，综合记录收齐 3 条尾批记录。
- 检查两种采样入档、原始负载电流、事件时间与波形联动、第三页启动恢复和工具栏切换。
- 注入队列溢出和写入故障，检查丢失数、最后成功序号和失败状态。验证负载断开、DRPD 停止读回异常以及软件退出时的日志保留和收尾。
- 使用完整性工具重新读取所有文件，核对文件大小、SHA-256、每个文件的记录数、会话内连续序号、最后停止事件中的排空证据，并验证损坏文件会报错。

一次 30.05 秒模拟联采接收并写入 624 条事件，其中电子负载测量 273 条、DRPD 模拟量 53 条、PD 报文 291 条、系统和状态事件 7 条。停止后待写与丢失计数均为 0，六个数据及诊断文件通过 SHA-256 校验。模拟会话和校验结果位于本机 `tmp/p5-prototype-sim-20261204-080122/`。

```powershell
python -m unittest discover -s tests -v
python tests/check_prototype_session.py "<会话目录>"
```

## 实机验收状态

2026-12-04 台架接入后，通过 COM15 连接 DRPD（`1.0.0-beta.1`），通过 COM19 连接电子负载 EL-F411（`0.3.8`）。完成一次 15.04 秒的双机被动采集。采集时 DRPD 为 `OBSERVER / SOURCE_FOUND`，电子负载输入为关闭，设定电流为 0 A。

| 短测项目 | 结果 |
| --- | --- |
| 电子负载测量 | 138 条，电压 0.5737–0.5775 V，电流 0 A。 |
| DRPD 遥测 | 28 条，VBUS 5.25–5.27 V，IBUS 0–0.01 A。 |
| DRPD 记录 | 4 条启动前已排队的设备事件。原始捕获与联合记录的子会话 ID、帧号、顺序和原始字节一致。事件可在联合波形中定位。 |
| 停止及会话 | DRPD 捕获 OFF，设备队列和待确认批次均为 0。写入 177 条，队列和丢失均为 0，六个文件通过 SHA-256 校验。两条串口已释放。 |

另通过上位机关闭并重连电子负载 COM19。综合会话标为失败并保存 21 条已接收记录，待写与丢失均为 0，DRPD 随后正常排空，两个串口最终释放。该测试覆盖主机串口会话断开，实物拔插留待台架测试。

保持原 OBSERVER 模式完成 300.002 秒被动联采。累计写入 2,919 条记录，待写与丢失均为 0，六个文件通过 SHA-256 校验。DRPD 停止后确认捕获 OFF，设备队列及待确认数均为 0。两台设备的串口在退出后释放。

| 长采数据 | 条数 | 电压范围 | 最大采样间隔 |
| --- | ---: | ---: | ---: |
| 电子负载测量 | 2,366 | 0.5725–0.5775 V | 430.7 ms |
| DRPD 遥测 | 546 | 5.25–5.27 V | 689.0 ms |
| 系统事件 | 7 | — | — |
| 新增 PD 报文 | 0 | — | — |

短测、重连和被动长采证据分别保存在 `tmp/p6-prototype-hardware-20261204-184053/`、`tmp/p6-prototype-hardware-20261204-184235/` 和 `tmp/p6-prototype-hardware-20261204-184316/`。

### SINK 主动联采

通过上位机把 DRPD 切换为 `SINK`，刷新确认 `ATTACHED / PE_SNK_READY`。电子负载保持输入关闭、设流 0 A。联采运行 **300.047 秒**，在采集期间发起 6 次源能力查询。采集结束后读回固定 **5 V / 3 A** 合约，状态为 `ACCEPTED`，Sink 错误码为 0。

| 验收项目 | 实测结果 |
| --- | --- |
| 双机测量 | 电子负载 2,436 条，0.5700–0.5775 V、0 A。DRPD 模拟量 544 条，5.28–5.29 V、0–0.01 A。最长采样间隔分别为 493.1 ms 和 878.5 ms。 |
| 协议与原始捕获 | 捕获 68 条，含 6 组 Get_Source_Cap、Source_Capabilities、Request、Accept、PS_RDY 交互。60 条 CRC 有效报文、4 条短脉冲解码记录和 4 条启动前设备事件均保留。综合记录与原始捕获的会话 ID、帧号、顺序和原始字节逐条一致，最后一帧为第 68 帧 GoodCRC。 |
| 界面与时间戳 | 原工作区切换期间采集继续，事件可定位到联合波形。采集期间 UTC 时间出现一次向后跳变，主机单调时间仍连续递增，持续时间和联合横轴按单调时钟计算。 |
| 停止及校验 | 捕获读回 OFF，设备队列和待确认数为 0。累计写入 3,055 条，待写和丢失均为 0。六个文件通过 SHA-256 校验。 |
| 异常演练及退出 | 从上位机断开电子负载串口后会话标为失败，保留 21 条记录，重连通过。DRPD 仍为 SINK，捕获关闭，两条 CDC 串口已释放。 |

本轮通过空载条件下的双机采样、主动 PD 交互、联合定位和完整落盘验收。电子负载输入侧仍约 0.575 V，负载侧供电、带载电流及模拟量变化的跨设备对照需在核对实际接点后验证。复刻固件的 SINK 模式请求关闭 USDS VBUS，台架核对时需区分 DRPD 的 VBUS 测点和电子负载实际接点。 [DRPD 模式说明](../phase4/P4_DEVICE_STATUS.md)

实采会话、`capture.drpd`、完整性摘要和合约读回保存在 `tmp/p6-prototype-hardware-20261204-185233/`。

### 负载侧供电修复后复测

2026-12-04 修复后在相同的 COM15 和 COM19 上复测，DRPD 为 `SINK / ATTACHED / PE_SNK_READY`，电子负载输入全程关闭。结束后读回固定 **9 V / 3 A** 合约，状态 `ACCEPTED`，Sink 错误码为 0。

| 复测项目 | 结果 |
| --- | --- |
| 负载侧电压 | 1,511 条，**9.0462–9.0512 V**，电流读数为 0 A。此前约 0.575 V 的现象未再出现。 |
| DRPD 侧测量 | 532 条，VBUS **9.21–9.22 V**，IBUS 0–0.01 A。按主机接收时间就近配对，DRPD 与负载读数差的中位数为 0.1713 V。 |
| 连续采集与协议 | **300.015 秒**。6 次源能力查询，60 条捕获记录均通过 CRC 校验，原始捕获与综合记录按会话 ID、帧号、顺序和原始字节逐条一致。最后一帧为第 60 帧 GoodCRC。 |
| 排空和完整性 | 累计写入 2,110 条。捕获关闭后设备队列、待确认数、待写与丢失计数均为 0。六个文件通过 SHA-256 校验。 |
| 断线演练与退出 | 从上位机断开电子负载串口后会话标为失败，保留 17 条记录，重连通过。最终 DRPD 保持 SINK，捕获关闭，两条 CDC 串口已释放。 |

本轮确认负载接入侧的空载电压恢复及联合数据链路通过。带载压降和电流对照留待带载工况验证。实采会话、原始捕获、`acceptance.json`、`reverification.json` 和 `sink_contract.json` 位于 `tmp/p6-prototype-hardware-20261204-191819/`。

| 验收项 | 台架记录要求 |
| --- | --- |
| HW01–HW05 双机连接与数据 | 记录两个独立端口、设备标识及固件。确认负载测量、DRPD 模拟量、PD 事件和共同主机时间轴。 |
| HW06 连续采集 | 保留至少 300 秒的真实会话目录，记录期间在原 USB PD 工作区产生若干可识别的协议事件。 |
| HW07–HW09 停止与完整性 | 保留最后一条报文、设备队列为零、写入队列为零、接收与写入计数、丢失数和校验工具输出。 |
| HW10 原工作区回归 | 台架确认独立连接、工作区切换、原始捕获与退出释放。 |

时间轴用于主机接收顺序和趋势对照。硬件同步偏差、设备端物理漏捕和 USB 线实物拔插留待专门台架测量。
