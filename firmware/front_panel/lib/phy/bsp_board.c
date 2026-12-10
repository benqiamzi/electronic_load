#include "bsp_board.h"
#include "board_pins.h"

void BSP_Board_GPIO_Init(void)
{
    GPIO_InitTypeDef gpio = {0};

    __HAL_RCC_GPIOA_CLK_ENABLE();
    __HAL_RCC_GPIOB_CLK_ENABLE();
    __HAL_RCC_GPIOF_CLK_ENABLE();

    /* Preload inactive levels before switching the pins to output mode. */
    BSP_LED_AllOff();
    BSP_Buzzer_Set(false);

    gpio.Mode = GPIO_MODE_OUTPUT_PP;
    gpio.Pull = GPIO_NOPULL;
    gpio.Speed = GPIO_SPEED_FREQ_LOW;

    gpio.Pin = LED0_Pin;
    HAL_GPIO_Init(LED0_GPIO_Port, &gpio);

    gpio.Pin = LED1_Pin;
    HAL_GPIO_Init(LED1_GPIO_Port, &gpio);

    gpio.Pin = LED2_Pin;
    HAL_GPIO_Init(LED2_GPIO_Port, &gpio);

    gpio.Pin = BUZZER_PWM_Pin;
    HAL_GPIO_Init(BUZZER_PWM_GPIO_Port, &gpio);

    BSP_LED_AllOff();
    BSP_Buzzer_Set(false);
}

void BSP_LED_Set(BSP_LED_Id led, bool on)
{
    /* LED circuitry is wired to +3V3; sink current to turn an LED on. */
    GPIO_PinState state = on ? GPIO_PIN_RESET : GPIO_PIN_SET;

    switch (led)
    {
        case BSP_LED_0:
            HAL_GPIO_WritePin(LED0_GPIO_Port, LED0_Pin, state);
            break;

        case BSP_LED_1:
            HAL_GPIO_WritePin(LED1_GPIO_Port, LED1_Pin, state);
            break;

        case BSP_LED_2:
            HAL_GPIO_WritePin(LED2_GPIO_Port, LED2_Pin, state);
            break;

        default:
            break;
    }
}

void BSP_LED_AllOff(void)
{
    HAL_GPIO_WritePin(LED0_GPIO_Port, LED0_Pin, GPIO_PIN_SET);
    HAL_GPIO_WritePin(LED1_GPIO_Port, LED1_Pin, GPIO_PIN_SET);
    HAL_GPIO_WritePin(LED2_GPIO_Port, LED2_Pin, GPIO_PIN_SET);
}

void BSP_Buzzer_Set(bool on)
{
    /* PB8 drives the base of NPN transistor Q8 through R47. */
    HAL_GPIO_WritePin(BUZZER_PWM_GPIO_Port,
                      BUZZER_PWM_Pin,
                      on ? GPIO_PIN_SET : GPIO_PIN_RESET);
}
