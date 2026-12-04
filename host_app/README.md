# 电子负载与 USB PD 上位机

一个程序包含「电子负载」和「USB PD 测试」两个工作区。**0.4.0** 提供适用于 Windows 10 1809 或更新版本及 Windows 11 的 x64 便携包。

## 下载并连接设备

1. 打开 [GitHub 发布页](https://github.com/benqiamzi/electronic_load/releases/tag/host-v0.4.0)，下载 `ElectronicLoadHost-0.4.0-windows-x64.zip`。
2. 解压整个 ZIP，打开其中的 `ElectronicLoadHost.exe`。请将可执行文件和同目录的 `_internal` 文件夹一起保留。便携包自带 Python 和 Qt。
3. 从左上角选择「电子负载」。用 USB 数据线连接设备，在软件中点「刷新」，选择 `Electronic Load CDC` 对应的 COM 口，再点「连接」。
4. 确认设备状态和测量值，选择输出环路，输入总恒流并应用，然后开启负载。切换环路后需重新开启负载。
5. 在「曲线工具」中开始或停止 CSV 记录。需要关载时可点「紧急关闭」发送 `INP OFF`。

如果找不到串口，先在 Windows 设备管理器检查 USB 串口是否出现，并确认数据线支持传输。如果串口打不开，请断开占用同一 COM 口的程序。设备连接后会用 `*IDN?` 验证身份。

## 电子负载

- 每秒约 10 次更新电压、电流、功率和双路温度，实时趋势图显示最近 60 秒。
- 支持 A 路、B 路及 A+B 双路。此版本允许设定 0～2.5 A 总恒流，双路模式下均分。
- 实时电流卡片和趋势图按参考电流表校正。CSV 保存 INA226 原始数据，便于复测。
- 可查看故障和固件状态。支持相应固件提供的风扇 PWM、DAC 调试和保护参数设置。

建议搭配本仓库 **0.3.7 或更新固件**。部分功能需设备协议支持，实际保护由电子负载固件执行。各功能对应的固件版本和查询命令见 [通信协议](docs/PROTOCOL.md)。

## USB PD 测试

1. 从左上角选择「USB PD 测试」，通过「设备 → 设备连接」选择 DRPD 的 USB CDC 串口。两台设备各用一个端口。
2. 用「开始捕获」记录报文。「总览」显示实时测量和报文，双击报文可查看字段和原始字节。「分析」菜单提供 PDO/RDO、VDM/VDO、Extended/EPR 和 Timestrip。
3. 按测试需要在「模式」中选择 OBSERVER 或 SINK。SINK 完成供电协商后，可通过「PDO选择」请求档位，或向源端发送协议查询。可用功能取决于 DRPD 固件。
4. 通过「文件」打开已有捕获进行离线回放，或通过「捕获」保存 `.drpd`、CSV 和解析结果。历史会话可导入或导出 `.drpd-session`。

切回「电子负载」时，运行中的 USB PD 捕获会继续。下次启动时软件恢复上次的工作区，串口由用户手动连接。详见 [USB PD 工作区](docs/phase3/P3_WORKSPACE_DESIGN.md) 和 [DRPD 功能说明](docs/phase4/P4_FINAL_ACCEPTANCE_REPORT.md)。

## 从源码运行

在仓库的 `host_app` 目录中执行。需要 64 位 Python 3.11 或更新版本。

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e .
.\.venv\Scripts\python.exe run.py
```

安装后也可运行 `.\.venv\Scripts\electronic-load-host.exe`。仓库根目录提供 VS Code 的上位机启动和单元测试配置。

## 目录和开发命令

| 路径 | 用途 |
| --- | --- |
| `electronic_load_gui/` | 界面、串口、协议解析及 CSV 记录 |
| `tests/` | 自动化测试，使用模拟串口 |
| `scripts/` | Windows 便携包构建和第三方许可收集 |
| `docs/` | 通信协议、发行说明和第三方许可 |

```powershell
.\.venv\Scripts\python.exe -m pip install -e ".[dev]" -c scripts/windows-release-constraints.txt
$env:QT_QPA_PLATFORM = "offscreen"
.\.venv\Scripts\python.exe -m unittest discover -s tests -v
Remove-Item Env:QT_QPA_PLATFORM
.\scripts\build-windows.ps1 -Python .\.venv\Scripts\python.exe
```

打包脚本会启动程序并切换到 USB PD 工作区，确认窗口能正常退出，然后在 `dist/` 生成便携 ZIP 和 SHA-256 校验文件。可用 `Get-FileHash <ZIP 文件路径> -Algorithm SHA256` 对照发布页的校验文件。

应用源代码采用 Apache License 2.0，便携包附有 `LICENSE`。依赖的许可文件和版本信息见 [第三方组件说明](docs/THIRD_PARTY.md)。
