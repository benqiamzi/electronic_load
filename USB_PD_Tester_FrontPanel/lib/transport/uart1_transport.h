#ifndef UART1_TRANSPORT_H
#define UART1_TRANSPORT_H

#include <stdbool.h>
#include <stdint.h>

typedef struct
{
    uint32_t uart_overrun;
    uint32_t framing;
    uint32_t noise;
    uint32_t parity;
    uint32_t dma_error;
    uint32_t rx_overflow;
    uint32_t rx_high_water;
    uint32_t tx_full;
    uint32_t tx_discarded;
    uint32_t recoveries;
    uint32_t restart_failures;
} Uart1TransportStats;

bool TRANSPORT_UART1_Init(void);
void TRANSPORT_UART1_Process(uint32_t now);
bool TRANSPORT_UART1_Send(const uint8_t *data, uint16_t size);

// A discontinuity discards the returned bytes and invalidates any partial protocol frame.
uint16_t TRANSPORT_UART1_Read(uint8_t *data, uint16_t limit, bool *discontinuity);
void TRANSPORT_UART1_GetStats(Uart1TransportStats *stats);

// ISR entry points called by the UART BSP.
void TRANSPORT_UART1_OnRxEvent(void);
void TRANSPORT_UART1_OnRxGap(void);
void TRANSPORT_UART1_OnTxComplete(void);
void TRANSPORT_UART1_OnError(uint32_t errors);

#endif
