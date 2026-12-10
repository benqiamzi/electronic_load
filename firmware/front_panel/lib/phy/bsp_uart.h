#ifndef BSP_UART_H
#define BSP_UART_H

#include "py32f0xx_hal.h"
#include <stdint.h>

HAL_StatusTypeDef BSP_UART1_Init(void);
HAL_StatusTypeDef BSP_UART1_Write(const uint8_t *data,
                                  uint16_t size,
                                  uint32_t timeout_ms);
void BSP_UART1_WriteString(const char *text);

#endif /* BSP_UART_H */
