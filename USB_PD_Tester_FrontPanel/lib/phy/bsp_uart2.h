#ifndef BSP_UART2_H
#define BSP_UART2_H

#include <stdbool.h>
#include <stdint.h>

bool BSP_UART2_Init(void);
uint8_t BSP_UART2_Read(uint8_t *data, uint8_t limit, bool *gap);
bool BSP_UART2_TryWrite(uint8_t byte);
void BSP_UART2_IRQHandler(void);

#endif
