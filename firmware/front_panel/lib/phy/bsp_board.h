#ifndef BSP_BOARD_H
#define BSP_BOARD_H

#include <stdbool.h>
#include <stdint.h>

typedef enum
{
    BSP_LED_0 = 0,
    BSP_LED_1,
    BSP_LED_2,
    BSP_LED_COUNT
} BSP_LED_Id;

void BSP_Board_GPIO_Init(void);
void BSP_LED_Set(BSP_LED_Id led, bool on);
void BSP_LED_AllOff(void);
void BSP_Buzzer_Set(bool on);

#endif /* BSP_BOARD_H */
