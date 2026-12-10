# Electronic Load

本仓库包含电子负载主控固件、前面板固件和 PC 上位机。

| 模块 | 路径 | 主要职责 |
| --- | --- | --- |
| STM32F411 主控 | [`firmware/`](firmware/README.md) | 负载控制、保护和 USB CDC 命令 |
| PY32F030 前面板 | [`USB_PD_Tester_FrontPanel/`](USB_PD_Tester_FrontPanel/README.md) | P1 板级初始化、流水灯和 UART1 启动日志 |
| PC 上位机 | [`host_app/`](host_app/README.md) | 图形界面、测量与自动化 |

## 前面板固件维护

- 在 `USB_PD_Tester_FrontPanel/` 使用独立的 CMake `Debug` 和 `Release` 预设。两块 MCU 各自生成和烧录自己的镜像。
- Puya SDK 版本由 [`sdk.lock`](USB_PD_Tester_FrontPanel/sdk.lock) 记录，通过模块的 bootstrap 脚本获取。Git 跟踪固件源码、构建配置和验收文档。SDK 下载目录及生成的 HEX、ELF、BIN 和 MAP 属于本地构建产物。
- PCB 引脚变更集中维护在 [`pins.cmake`](USB_PD_Tester_FrontPanel/cmake/pins.cmake)，并同步 [`PINMAP.md`](USB_PD_Tester_FrontPanel/docs/PINMAP.md)。当前 P1 的 UART1 用于启动日志。后续增加主控通信协议时，两端的接口定义和联调记录应随同一次变更提交。
- 变更前面板后构建两种配置。上板时按 [P1 验收清单](USB_PD_Tester_FrontPanel/docs/P1_ACCEPTANCE.md) 检查 SWD、LED 和串口。
