#ifndef BSP_UART_H
#define BSP_UART_H

#include <stdbool.h>
#include <stdint.h>

enum
{
    UART1_ERROR_OVERRUN = 1U << 0,
    UART1_ERROR_FRAMING = 1U << 1,
    UART1_ERROR_NOISE = 1U << 2,
    UART1_ERROR_PARITY = 1U << 3,
    UART1_ERROR_DMA = 1U << 4
};

bool BSP_UART1_Init(void);
bool BSP_UART1_StartRx(uint8_t *data, uint16_t size);
bool BSP_UART1_StartTx(uint8_t *data, uint16_t size);
bool BSP_UART1_Abort(void);
uint16_t BSP_UART1_RxRemaining(void);
void BSP_UART1_RxDMA_IRQHandler(void);
void BSP_UART1_TxDMA_IRQHandler(void);
void BSP_UART1_IRQHandler(void);

#endif
