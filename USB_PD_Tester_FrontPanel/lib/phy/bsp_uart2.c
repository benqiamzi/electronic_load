#include "bsp_uart2.h"

#include "board_pins.h"
#include "irq_critical.h"

enum { RX_SIZE = 32U, RX_MASK = RX_SIZE - 1U };

static volatile uint8_t rx_buffer[RX_SIZE];
static volatile uint8_t rx_head;
static volatile uint8_t rx_tail;
static volatile bool rx_gap;

bool BSP_UART2_Init(void)
{
    UART2_TX_GPIO_CLK_ENABLE();
    UART2_RX_GPIO_CLK_ENABLE();
    __HAL_RCC_USART2_CLK_ENABLE();

    GPIO_InitTypeDef gpio = {
        .Pin = UART2_TX_Pin,
        .Mode = GPIO_MODE_AF_PP,
        .Pull = GPIO_PULLUP,
        .Speed = GPIO_SPEED_FREQ_LOW,
        .Alternate = UART2_TX_AF,
    };
    HAL_GPIO_Init(UART2_TX_GPIO_Port, &gpio);
    gpio.Pin = UART2_RX_Pin;
    gpio.Alternate = UART2_RX_AF;
    HAL_GPIO_Init(UART2_RX_GPIO_Port, &gpio);

    UART_HandleTypeDef uart = {
        .Instance = UART2_INSTANCE,
        .Init = {
            .BaudRate = BOARD_UART2_BAUDRATE,
            .WordLength = UART_WORDLENGTH_8B,
            .StopBits = UART_STOPBITS_1,
            .Parity = UART_PARITY_NONE,
            .Mode = UART_MODE_TX_RX,
            .HwFlowCtl = UART_HWCONTROL_NONE,
            .OverSampling = UART_OVERSAMPLING_16,
        },
    };
    if (HAL_UART_Init(&uart) != HAL_OK)
    {
        return false;
    }

    HAL_NVIC_SetPriority(USART2_IRQn, 2U, 0U);
    SET_BIT(UART2_INSTANCE->CR3, USART_CR3_EIE);
    SET_BIT(UART2_INSTANCE->CR1, USART_CR1_RXNEIE);
    HAL_NVIC_EnableIRQ(USART2_IRQn);
    return true;
}

void BSP_UART2_IRQHandler(void)
{
    const uint32_t errors = USART_SR_ORE | USART_SR_FE | USART_SR_NE | USART_SR_PE;
    const uint32_t status = UART2_INSTANCE->SR;
    if ((status & (errors | USART_SR_RXNE)) == 0U)
    {
        return;
    }

    // The status read followed by the data read clears RXNE and line errors.
    const uint8_t byte = (uint8_t)UART2_INSTANCE->DR;
    const uint8_t next = (rx_head + 1U) & RX_MASK;
    if ((status & errors) != 0U || next == rx_tail)
    {
        rx_gap = true;
        return;
    }
    rx_buffer[rx_head] = byte;
    rx_head = next;
}

uint8_t BSP_UART2_Read(uint8_t *data, uint8_t limit, bool *gap)
{
    *gap = false;
    if (rx_head == rx_tail && !rx_gap)
    {
        return 0U;
    }

    const uint32_t mask = IRQ_Save();
    const uint8_t head = rx_head;
    *gap = rx_gap;
    if (rx_gap)
    {
        rx_tail = head;
        rx_gap = false;
    }
    uint8_t count = 0U;
    while (rx_tail != head && count < limit)
    {
        data[count++] = rx_buffer[rx_tail];
        rx_tail = (rx_tail + 1U) & RX_MASK;
    }
    IRQ_Restore(mask);
    return count;
}

bool BSP_UART2_TryWrite(uint8_t byte)
{
    if ((UART2_INSTANCE->SR & USART_SR_TXE) == 0U)
    {
        return false;
    }
    UART2_INSTANCE->DR = byte;
    return true;
}
