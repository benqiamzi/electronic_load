#pragma once

#include "stm32f4xx_hal.h"

inline constexpr void *INA226_INT_GPIO_Port = nullptr;
inline constexpr uint16_t INA226_INT_Pin = 0;
inline constexpr uint8_t GPIO_PIN_RESET = 0;
inline constexpr uint8_t GPIO_PIN_SET = 1;

inline uint8_t HAL_GPIO_ReadPin(void *, uint16_t) { return GPIO_PIN_SET; }
