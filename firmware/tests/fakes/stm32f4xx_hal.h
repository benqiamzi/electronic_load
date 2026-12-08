#pragma once

#include "stm32f4xx.h"

struct SPI_HandleTypeDef {};
struct TIM_HandleTypeDef {};

inline uint32_t testTick = 0;
inline uint32_t HAL_GetTick() { return testTick; }
