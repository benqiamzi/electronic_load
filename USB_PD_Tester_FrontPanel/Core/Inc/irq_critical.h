#ifndef IRQ_CRITICAL_H
#define IRQ_CRITICAL_H

#include "py32f0xx_hal.h"

static inline uint32_t IRQ_Save(void)
{
    const uint32_t mask = __get_PRIMASK();
    __disable_irq();
    return mask;
}

static inline void IRQ_Restore(uint32_t mask)
{
    __set_PRIMASK(mask);
}

#endif
