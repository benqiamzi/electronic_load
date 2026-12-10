#include "encoder.h"
#include "board_pins.h"
#include "irq_critical.h"

static TIM_HandleTypeDef timer;
static volatile uint32_t falling_tick;
static volatile bool falling_pending;

bool BSP_Encoder_Init(void)
{
    ENC_A_GPIO_CLK_ENABLE();
    ENC_B_GPIO_CLK_ENABLE();
    __HAL_RCC_GPIOA_CLK_ENABLE();
    __HAL_RCC_SYSCFG_CLK_ENABLE();
    __HAL_RCC_TIM3_CLK_ENABLE();

    GPIO_InitTypeDef gpio = {
        .Pin = ENC_A_Pin,
        .Mode = GPIO_MODE_AF_PP,
        .Pull = GPIO_PULLUP,
        .Speed = GPIO_SPEED_FREQ_LOW,
        .Alternate = ENC_A_AF,
    };
    HAL_GPIO_Init(ENC_A_GPIO_Port, &gpio);
    gpio.Pin = ENC_B_Pin;
    gpio.Alternate = ENC_B_AF;
    HAL_GPIO_Init(ENC_B_GPIO_Port, &gpio);

    timer.Instance = TIM3;
    timer.Init.CounterMode = TIM_COUNTERMODE_UP;
    timer.Init.Period = UINT16_MAX;
    timer.Init.ClockDivision = TIM_CLOCKDIVISION_DIV1;
    TIM_Encoder_InitTypeDef inputs = {
        .EncoderMode = TIM_ENCODERMODE_TI12,
        .IC1Polarity = TIM_ICPOLARITY_RISING,
        .IC1Selection = TIM_ICSELECTION_DIRECTTI,
        .IC1Prescaler = TIM_ICPSC_DIV1,
        .IC1Filter = P2_ENCODER_FILTER,
        .IC2Polarity = TIM_ICPOLARITY_RISING,
        .IC2Selection = TIM_ICSELECTION_DIRECTTI,
        .IC2Prescaler = TIM_ICPSC_DIV1,
        .IC2Filter = P2_ENCODER_FILTER,
    };
    if (HAL_TIM_Encoder_Init(&timer, &inputs) != HAL_OK ||
        HAL_TIM_Encoder_Start(&timer, TIM_CHANNEL_ALL) != HAL_OK)
    {
        return false;
    }

    gpio.Pin = ENC_SW_Pin;
    gpio.Mode = GPIO_MODE_IT_FALLING;
    gpio.Pull = GPIO_NOPULL;
    HAL_GPIO_Init(ENC_SW_GPIO_Port, &gpio);
    __HAL_GPIO_EXTI_CLEAR_IT(ENC_SW_Pin);
    HAL_NVIC_SetPriority(EXTI4_15_IRQn, 2U, 0U);
    HAL_NVIC_EnableIRQ(EXTI4_15_IRQn);
    return true;
}

uint16_t BSP_Encoder_Count(void)
{
    return (uint16_t)__HAL_TIM_GET_COUNTER(&timer);
}

bool BSP_Encoder_ButtonPressed(void)
{
    return HAL_GPIO_ReadPin(ENC_SW_GPIO_Port, ENC_SW_Pin) == GPIO_PIN_RESET;
}

bool BSP_Encoder_TakeFallingEdge(uint32_t *tick)
{
    const uint32_t mask = IRQ_Save();
    const bool pending = falling_pending;
    if (pending)
    {
        *tick = falling_tick;
        falling_pending = false;
    }
    IRQ_Restore(mask);
    return pending;
}

void BSP_Encoder_EXTI_IRQHandler(void)
{
    HAL_GPIO_EXTI_IRQHandler(ENC_SW_Pin);
}

void HAL_GPIO_EXTI_Callback(uint16_t pin)
{
    if (pin == ENC_SW_Pin)
    {
        falling_tick = HAL_GetTick();
        falling_pending = true;
    }
}
