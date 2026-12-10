#include "bsp_uart.h"
#include "board_pins.h"

#include <stddef.h>
#include <string.h>

static UART_HandleTypeDef s_uart1;

HAL_StatusTypeDef BSP_UART1_Init(void)
{
    s_uart1.Instance = UART1_INSTANCE;
    s_uart1.Init.BaudRate = BOARD_UART1_BAUDRATE;
    s_uart1.Init.WordLength = UART_WORDLENGTH_8B;
    s_uart1.Init.StopBits = UART_STOPBITS_1;
    s_uart1.Init.Parity = UART_PARITY_NONE;
    s_uart1.Init.Mode = UART_MODE_TX_RX;
    s_uart1.Init.HwFlowCtl = UART_HWCONTROL_NONE;
    s_uart1.Init.OverSampling = UART_OVERSAMPLING_16;

    return HAL_UART_Init(&s_uart1);
}

HAL_StatusTypeDef BSP_UART1_Write(const uint8_t *data,
                                  uint16_t size,
                                  uint32_t timeout_ms)
{
    if ((data == NULL) || (size == 0U))
    {
        return HAL_ERROR;
    }

    return HAL_UART_Transmit(&s_uart1, (uint8_t *)data, size, timeout_ms);
}

void BSP_UART1_WriteString(const char *text)
{
    size_t length;

    if (text == NULL)
    {
        return;
    }

    length = strlen(text);
    if (length == 0U)
    {
        return;
    }

    if (length > 0xFFFFU)
    {
        length = 0xFFFFU;
    }

    (void)HAL_UART_Transmit(&s_uart1,
                            (uint8_t *)text,
                            (uint16_t)length,
                            100U);
}

/* HAL calls this hook from HAL_UART_Init(). */
void HAL_UART_MspInit(UART_HandleTypeDef *huart)
{
    GPIO_InitTypeDef gpio = {0};

    if (huart->Instance == USART1)
    {
        UART1_TX_GPIO_CLK_ENABLE();
        UART1_RX_GPIO_CLK_ENABLE();
        __HAL_RCC_USART1_CLK_ENABLE();

        gpio.Mode = GPIO_MODE_AF_PP;
        gpio.Pull = GPIO_PULLUP;
        gpio.Speed = GPIO_SPEED_FREQ_HIGH;

        gpio.Pin = UART1_TX_Pin;
        gpio.Alternate = UART1_TX_AF;
        HAL_GPIO_Init(UART1_TX_GPIO_Port, &gpio);

        gpio.Pin = UART1_RX_Pin;
        gpio.Alternate = UART1_RX_AF;
        HAL_GPIO_Init(UART1_RX_GPIO_Port, &gpio);
    }
}

void HAL_UART_MspDeInit(UART_HandleTypeDef *huart)
{
    if (huart->Instance == USART1)
    {
        __HAL_RCC_USART1_CLK_DISABLE();
        HAL_GPIO_DeInit(UART1_TX_GPIO_Port, UART1_TX_Pin);
        HAL_GPIO_DeInit(UART1_RX_GPIO_Port, UART1_RX_Pin);
    }
}
