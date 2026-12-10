#include "bsp_uart.h"

#include "board_pins.h"
#include "lib/transport/uart1_transport.h"

static UART_HandleTypeDef uart;
static DMA_HandleTypeDef rx_dma;
static DMA_HandleTypeDef tx_dma;
static bool dma_ready;

bool BSP_UART1_Init(void)
{
    uart.Instance = UART1_INSTANCE;
    uart.Init.BaudRate = BOARD_UART1_BAUDRATE;
    uart.Init.WordLength = UART_WORDLENGTH_8B;
    uart.Init.StopBits = UART_STOPBITS_1;
    uart.Init.Parity = UART_PARITY_NONE;
    uart.Init.Mode = UART_MODE_TX_RX;
    uart.Init.HwFlowCtl = UART_HWCONTROL_NONE;
    uart.Init.OverSampling = UART_OVERSAMPLING_16;
    return HAL_UART_Init(&uart) == HAL_OK && dma_ready;
}

void HAL_UART_MspInit(UART_HandleTypeDef *handle)
{
    if (handle->Instance != UART1_INSTANCE)
    {
        return;
    }

    UART1_TX_GPIO_CLK_ENABLE();
    UART1_RX_GPIO_CLK_ENABLE();
    __HAL_RCC_USART1_CLK_ENABLE();
    __HAL_RCC_DMA_CLK_ENABLE();

    GPIO_InitTypeDef gpio = {
        .Pin = UART1_TX_Pin,
        .Mode = GPIO_MODE_AF_PP,
        .Pull = GPIO_PULLUP,
        .Speed = GPIO_SPEED_FREQ_HIGH,
        .Alternate = UART1_TX_AF,
    };
    HAL_GPIO_Init(UART1_TX_GPIO_Port, &gpio);
    gpio.Pin = UART1_RX_Pin;
    gpio.Alternate = UART1_RX_AF;
    HAL_GPIO_Init(UART1_RX_GPIO_Port, &gpio);

    rx_dma.Instance = DMA1_Channel1;
    rx_dma.Init.Direction = DMA_PERIPH_TO_MEMORY;
    rx_dma.Init.PeriphInc = DMA_PINC_DISABLE;
    rx_dma.Init.MemInc = DMA_MINC_ENABLE;
    rx_dma.Init.PeriphDataAlignment = DMA_PDATAALIGN_BYTE;
    rx_dma.Init.MemDataAlignment = DMA_MDATAALIGN_BYTE;
    rx_dma.Init.Mode = DMA_CIRCULAR;
    rx_dma.Init.Priority = DMA_PRIORITY_HIGH;

    tx_dma.Instance = DMA1_Channel2;
    tx_dma.Init = rx_dma.Init;
    tx_dma.Init.Direction = DMA_MEMORY_TO_PERIPH;
    tx_dma.Init.Mode = DMA_NORMAL;
    tx_dma.Init.Priority = DMA_PRIORITY_MEDIUM;

    dma_ready = HAL_DMA_Init(&rx_dma) == HAL_OK && HAL_DMA_Init(&tx_dma) == HAL_OK;
    if (!dma_ready)
    {
        return;
    }
    HAL_DMA_ChannelMap(&rx_dma, DMA_CHANNEL_MAP_USART1_RX);
    HAL_DMA_ChannelMap(&tx_dma, DMA_CHANNEL_MAP_USART1_TX);
    __HAL_LINKDMA(handle, hdmarx, rx_dma);
    __HAL_LINKDMA(handle, hdmatx, tx_dma);

    HAL_NVIC_SetPriority(DMA1_Channel1_IRQn, 1U, 0U);
    HAL_NVIC_SetPriority(DMA1_Channel2_3_IRQn, 1U, 0U);
    HAL_NVIC_SetPriority(USART1_IRQn, 1U, 0U);
    HAL_NVIC_EnableIRQ(DMA1_Channel1_IRQn);
    HAL_NVIC_EnableIRQ(DMA1_Channel2_3_IRQn);
    HAL_NVIC_EnableIRQ(USART1_IRQn);
}

bool BSP_UART1_StartRx(uint8_t *data, uint16_t size)
{
    if (HAL_DMA_GetState(&rx_dma) != HAL_DMA_STATE_READY ||
        HAL_UART_Receive_DMA(&uart, data, size) != HAL_OK)
    {
        return false;
    }
    __HAL_UART_ENABLE_IT(&uart, UART_IT_IDLE);
    return true;
}

bool BSP_UART1_StartTx(uint8_t *data, uint16_t size)
{
    return HAL_DMA_GetState(&tx_dma) == HAL_DMA_STATE_READY &&
           HAL_UART_Transmit_DMA(&uart, data, size) == HAL_OK;
}

bool BSP_UART1_Abort(void)
{
    __HAL_UART_DISABLE_IT(&uart, UART_IT_IDLE);
    if (HAL_UART_Abort(&uart) != HAL_OK)
    {
        return false;
    }
    // A DMA error can clear a UART request before HAL abort sees it.
    const bool have_rx = HAL_DMA_GetState(&rx_dma) == HAL_DMA_STATE_READY ||
                         HAL_DMA_Abort(&rx_dma) == HAL_OK;
    const bool have_tx = HAL_DMA_GetState(&tx_dma) == HAL_DMA_STATE_READY ||
                         HAL_DMA_Abort(&tx_dma) == HAL_OK;
    return have_rx && have_tx;
}

uint16_t BSP_UART1_RxRemaining(void)
{
    return (uint16_t)__HAL_DMA_GET_COUNTER(&rx_dma);
}

void BSP_UART1_RxDMA_IRQHandler(void)
{
    if (__HAL_DMA_GET_FLAG(&rx_dma, __HAL_DMA_GET_HT_FLAG_INDEX(&rx_dma)) &&
        __HAL_DMA_GET_FLAG(&rx_dma, __HAL_DMA_GET_TC_FLAG_INDEX(&rx_dma)))
    {
        // Both flags pending means at least one sampling window was missed.
        TRANSPORT_UART1_OnRxGap();
    }
    HAL_DMA_IRQHandler(&rx_dma);
}

void BSP_UART1_TxDMA_IRQHandler(void)
{
    HAL_DMA_IRQHandler(&tx_dma);
}

void BSP_UART1_IRQHandler(void)
{
    // Let HAL capture UART error bits before the SR/DR read clears IDLE.
    HAL_UART_IRQHandler(&uart);
    if (__HAL_UART_GET_IT_SOURCE(&uart, UART_IT_IDLE) &&
        __HAL_UART_GET_FLAG(&uart, UART_FLAG_IDLE))
    {
        __HAL_UART_CLEAR_IDLEFLAG(&uart);
        TRANSPORT_UART1_OnRxEvent();
    }
}

void HAL_UART_RxHalfCpltCallback(UART_HandleTypeDef *handle)
{
    if (handle == &uart)
    {
        TRANSPORT_UART1_OnRxEvent();
    }
}

void HAL_UART_RxCpltCallback(UART_HandleTypeDef *handle)
{
    if (handle == &uart)
    {
        TRANSPORT_UART1_OnRxEvent();
    }
}

void HAL_UART_TxCpltCallback(UART_HandleTypeDef *handle)
{
    if (handle == &uart)
    {
        TRANSPORT_UART1_OnTxComplete();
    }
}

void HAL_UART_ErrorCallback(UART_HandleTypeDef *handle)
{
    if (handle == &uart)
    {
        const uint32_t hal = HAL_UART_GetError(handle);
        const uint32_t flags =
            ((hal & HAL_UART_ERROR_ORE) ? UART1_ERROR_OVERRUN : 0U) |
            ((hal & HAL_UART_ERROR_FE) ? UART1_ERROR_FRAMING : 0U) |
            ((hal & HAL_UART_ERROR_NE) ? UART1_ERROR_NOISE : 0U) |
            ((hal & HAL_UART_ERROR_PE) ? UART1_ERROR_PARITY : 0U) |
            ((hal & HAL_UART_ERROR_DMA) ? UART1_ERROR_DMA : 0U);
        TRANSPORT_UART1_OnError(flags);
    }
}
