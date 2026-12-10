#include "buzzer.h"

#include "board_pins.h"
#include "bsp_board.h"
#include "buzzer_timing.h"

static TIM_HandleTypeDef timer;
static uint32_t play_started;
static uint32_t play_duration;

static uint32_t TimerClockHz(void)
{
    const uint32_t peripheral_hz = HAL_RCC_GetPCLK1Freq();
    return peripheral_hz == HAL_RCC_GetHCLKFreq() ? peripheral_hz : 2U * peripheral_hz;
}

BspBuzzerMode BSP_Buzzer_Mode(void)
{
    return (BspBuzzerMode)P2_BUZZER_MODE;
}

bool BSP_Buzzer_Init(void)
{
    BSP_Buzzer_Set(false);
    if (BSP_Buzzer_Mode() != BSP_BUZZER_PASSIVE)
    {
        return true;
    }

    __HAL_RCC_TIM16_CLK_ENABLE();
    timer.Instance = TIM16;
    timer.Init.CounterMode = TIM_COUNTERMODE_UP;
    timer.Init.Period = 1U;
    timer.Init.ClockDivision = TIM_CLOCKDIVISION_DIV1;
    if (HAL_TIM_PWM_Init(&timer) != HAL_OK)
    {
        return false;
    }

    TIM_OC_InitTypeDef channel = {0};
    channel.OCMode = TIM_OCMODE_PWM1;
    channel.OCPolarity = TIM_OCPOLARITY_HIGH;
    channel.OCIdleState = TIM_OCIDLESTATE_RESET;
    if (HAL_TIM_PWM_ConfigChannel(&timer, &channel, TIM_CHANNEL_1) != HAL_OK)
    {
        return false;
    }

    // Keep the output low until a tone has been requested.
    GPIO_InitTypeDef gpio = {
        .Pin = BUZZER_PWM_Pin,
        .Mode = GPIO_MODE_AF_PP,
        .Pull = GPIO_PULLDOWN,
        .Speed = GPIO_SPEED_FREQ_LOW,
        .Alternate = BUZZER_PWM_AF,
    };
    HAL_GPIO_Init(BUZZER_PWM_GPIO_Port, &gpio);
    return true;
}

void BSP_Buzzer_Stop(void)
{
    play_duration = 0U;
    if (BSP_Buzzer_Mode() == BSP_BUZZER_PASSIVE && timer.Instance != NULL)
    {
        __HAL_TIM_SET_COMPARE(&timer, TIM_CHANNEL_1, 0U);
        (void)HAL_TIM_PWM_Stop(&timer, TIM_CHANNEL_1);
    }
    BSP_Buzzer_Set(false);
}

bool BSP_Buzzer_SetTone(uint32_t frequency_hz, uint8_t duty_percent)
{
    if (duty_percent > 100U)
    {
        return false;
    }
    if (duty_percent == 0U)
    {
        BSP_Buzzer_Stop();
        return true;
    }

    switch (BSP_Buzzer_Mode())
    {
        case BSP_BUZZER_ACTIVE:
            play_duration = 0U;
            BSP_Buzzer_Set(true);
            return true;

        case BSP_BUZZER_PASSIVE:
        {
            BuzzerPwm pwm;
            if (!Buzzer_CalculatePwm(TimerClockHz(), frequency_hz, duty_percent, &pwm))
            {
                return false;
            }

            BSP_Buzzer_Stop();
            __HAL_TIM_SET_PRESCALER(&timer, pwm.prescaler);
            __HAL_TIM_SET_AUTORELOAD(&timer, pwm.period);
            __HAL_TIM_SET_COMPARE(&timer, TIM_CHANNEL_1, pwm.compare);
            __HAL_TIM_SET_COUNTER(&timer, 0U);
            // Latch the prescaler and the preloaded compare before enabling output.
            (void)HAL_TIM_GenerateEvent(&timer, TIM_EVENTSOURCE_UPDATE);
            return HAL_TIM_PWM_Start(&timer, TIM_CHANNEL_1) == HAL_OK;
        }

        default:
            return false;
    }
}

bool BSP_Buzzer_Beep(uint32_t frequency_hz, uint8_t duty_percent, uint32_t duration_ms)
{
    if (duration_ms == 0U || duty_percent == 0U ||
        !BSP_Buzzer_SetTone(frequency_hz, duty_percent))
    {
        return false;
    }
    play_started = HAL_GetTick();
    play_duration = duration_ms;
    return true;
}

void BSP_Buzzer_Process(uint32_t now_ms)
{
    if (play_duration != 0U && now_ms - play_started >= play_duration)
    {
        BSP_Buzzer_Stop();
    }
}
