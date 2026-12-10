# P2 外设资源

| PCB 网络 | MCU 引脚 | 外设配置 | IRQ |
| --- | --- | --- | --- |
| BUZZER_PWM | PB8 | 有源装配用高有效 GPIO，无源装配用 AF2 TIM16_CH1 PWM1 | 无 |
| ENC_A / ENC_B | PB4 / PB5 | AF1，TIM3 CH1/CH2 TI12，内部弱上拉 | 无，轮询 CNT |
| ENC_SW | PA15 | GPIO 低有效，EXTI15 下降沿 | EXTI4_15_IRQHandler |
| UART1_RX | PA3 | AF1, USART1 RX, DMA1 通道 1 循环，请求 6 | DMA1_Channel1_IRQHandler |
| UART1_TX | PA2 | AF1, USART1 TX, DMA1 通道 2 普通，请求 5 | DMA1_Channel2_3_IRQHandler |
| USART1 | PA2 / PA3 | 115200 8N1, IDLE 和错误检测 | USART1_IRQHandler |

DMA 通道 3 留给后续外设。DMA 请求由 SYSCFG 映射至选定通道。项目的 Puya HAL 提供 `HAL_DMA_ChannelMap` 与 `HAL_UART_Receive_DMA`。本版本 USART HAL 提供 DMA 半传输和全传输回调，IDLE 由 USART1 IRQ 单独处理。引脚及 IRQ 以 [PY32F030 数据手册](https://www.puyasemi.com/download_path/%E6%95%B0%E6%8D%AE%E6%89%8B%E5%86%8C/MCU%20%E5%BE%AE%E5%A4%84%E7%90%86%E5%99%A8/PY32F030_Datasheet_V2.3.pdf#page=53)、[PY32F030 参考手册](https://www.puyasemi.com/download_path/%E7%94%A8%E6%88%B7%E6%89%8B%E5%86%8C/MCU%20%E5%BE%AE%E5%A4%84%E7%90%86%E5%99%A8/PY32F030_Reference_Manual_V1.3.pdf#page=110)以及工程 CMSIS 和启动文件核对。

USART1 RX 中断和前台根据 DMA 剩余计数更新同一个生产位置。实板抓包发现，解析器偶尔会取得与 DMA 最终写入值不符的字节。前台以 1 ms 为周期，读取上一周期已观测到的字节，并复核复制结果。两次读取不一致时保留消费位置，下一周期重试。复制前后均检查最新生产位置是否覆盖未读数据。DMA 重启时从环形缓冲区起点重新建立游标。

## 装配与校准

- 用户于 2026-12-10 确认 BUZZER1 为 5 V 有源蜂鸣器，默认 `P2_BUZZER_MODE=ACTIVE`，PB8 上电拉低，有效播放期间拉高。`PASSIVE` 保留为无源装配的 TIM16 PWM 变体。
- 本板慢速实测每格 4 个 TIM3 计数，顺时针递减。默认配置将顺时针上报为正档位。快速转动时仍需测量漏步和滤波裕量。
- UART1 二进制帧是联调草案。主控端采用前须由两端共同确认协议参数。

## Timer and encoder calibration

The timer clock follows APB PCLK at divider 1 and twice PCLK otherwise. PWM parameters are recalculated using the selected clock. The EC11L1525G01 shown in the board netlist is rated at 15 pulses per revolution for 30 detents. TI12 counts both channels on both edges, so 2 counts per detent is the starting configuration. The default TIM3 filter code is 6 and direction multiplier is +1. Confirm the fitted part, direction and detent counts on the board. [PY32F030 clock tree](https://www.puyasemi.com/download_path/%E7%94%A8%E6%88%B7%E6%89%8B%E5%86%8C/MCU%20%E5%BE%AE%E5%A4%84%E7%90%86%E5%99%A8/PY32F030_Reference_Manual_V1.3.pdf#page=66) [EC11L1525G01 specification](https://xonstorage.z8.web.core.windows.net/pdf/alps_ec11l1525g01_apr22_xonlink.pdf#page=4)
