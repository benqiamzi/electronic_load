#ifndef BSP_BUZZER_H
#define BSP_BUZZER_H

#include <stdbool.h>
#include <stdint.h>

typedef enum
{
    BSP_BUZZER_DISABLED = 0,
    BSP_BUZZER_PASSIVE = 1,
    BSP_BUZZER_ACTIVE = 2
} BspBuzzerMode;

bool BSP_Buzzer_Init(void);
BspBuzzerMode BSP_Buzzer_Mode(void);
bool BSP_Buzzer_SetTone(uint32_t frequency_hz, uint8_t duty_percent);
bool BSP_Buzzer_Beep(uint32_t frequency_hz, uint8_t duty_percent, uint32_t duration_ms);
void BSP_Buzzer_Stop(void);
void BSP_Buzzer_Process(uint32_t now_ms);

#endif
