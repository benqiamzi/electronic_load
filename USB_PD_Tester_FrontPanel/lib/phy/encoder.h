#ifndef BSP_ENCODER_H
#define BSP_ENCODER_H

#include <stdbool.h>
#include <stdint.h>

bool BSP_Encoder_Init(void);
uint16_t BSP_Encoder_Count(void);
bool BSP_Encoder_ButtonPressed(void);
bool BSP_Encoder_TakeFallingEdge(uint32_t *tick);
void BSP_Encoder_EXTI_IRQHandler(void);

#endif
