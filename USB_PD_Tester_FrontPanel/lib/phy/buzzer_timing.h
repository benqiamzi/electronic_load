#ifndef BUZZER_TIMING_H
#define BUZZER_TIMING_H

#include <stdbool.h>
#include <stdint.h>

typedef struct
{
    uint16_t prescaler;
    uint16_t period;
    uint16_t compare;
} BuzzerPwm;

static inline bool Buzzer_CalculatePwm(uint32_t timer_hz, uint32_t hz,
                                       uint8_t duty, BuzzerPwm *pwm)
{
    if (hz == 0U || hz > timer_hz / 2U || duty > 100U)
    {
        return false;
    }

    const uint32_t counts = (timer_hz + hz / 2U) / hz;
    // Limit the period to UINT16_MAX counts so compare can also represent 100%.
    const uint32_t divider = (counts + UINT16_MAX - 1U) / UINT16_MAX;
    const uint32_t divided_hz = hz * divider;
    const uint32_t period = (timer_hz + divided_hz / 2U) / divided_hz;
    pwm->prescaler = (uint16_t)(divider - 1U);
    pwm->period = (uint16_t)(period - 1U);
    pwm->compare = (uint16_t)((period * duty + 50U) / 100U);
    return true;
}

#endif
