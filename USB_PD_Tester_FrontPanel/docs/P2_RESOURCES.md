# P2 外设资源

| PCB 网络 | MCU 引脚 | 外设配置 | IRQ |
| --- | --- | --- | --- |
| BUZZER_PWM | PB8 | AF2, TIM16_CH1, PWM1, 高有效 | 无 |
| ENC_A / ENC_B | PB4 / PB5 | AF1, TIM3 CH1/CH2, Encoder TI12 | 无，轮询 CNT |
| ENC_SW | PA15 | GPIO 低有效，EXTI15 下降沿 | EXTI4_15_IRQHandler |
| UART1_RX | PA3 | AF1, USART1 RX, DMA1 通道 1 循环，请求 6 | DMA1_Channel1_IRQHandler |
| UART1_TX | PA2 | AF1, USART1 TX, DMA1 通道 2 普通，请求 5 | DMA1_Channel2_3_IRQHandler |
| USART1 | PA2 / PA3 | 115200 8N1, IDLE 和错误检测 | USART1_IRQHandler |

DMA 通道 3 留给后续外设。DMA 请求由 SYSCFG 映射至选定通道。项目的 Puya HAL 提供 `HAL_DMA_ChannelMap` 与 `HAL_UART_Receive_DMA`。本版本 USART HAL 提供 DMA 半传输和全传输回调，IDLE 由 USART1 IRQ 单独处理。引脚及 IRQ 以 [PY32F030 数据手册](https://www.puyasemi.com/download_path/%E6%95%B0%E6%8D%AE%E6%89%8B%E5%86%8C/MCU%20%E5%BE%AE%E5%A4%84%E7%90%86%E5%99%A8/PY32F030_Datasheet_V2.3.pdf#page=53)、[PY32F030 参考手册](https://www.puyasemi.com/download_path/%E7%94%A8%E6%88%B7%E6%89%8B%E5%86%8C/MCU%20%E5%BE%AE%E5%A4%84%E7%90%86%E5%99%A8/PY32F030_Reference_Manual_V1.3.pdf#page=110)以及工程 CMSIS 和启动文件核对。

## 硬件待确认项

- PCB 原理图将 `BUZZER1` 标为 3 kHz，并由 5 V 供电。该标注不足以确认装配件为有源或无源。默认 `P2_BUZZER_MODE=DISABLED`。确认实物后选择 `PASSIVE`（TIM16 PWM）或 `ACTIVE`（GPIO 开关）。
- 编码器的方向、每格计数和输入滤波需用实物确认。校准前可读取原始 TIM3 计数。
- UART1 二进制帧是联调草案。主控端采用前须由两端共同确认协议参数。
