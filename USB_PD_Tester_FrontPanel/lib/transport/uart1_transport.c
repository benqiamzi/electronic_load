#include "uart1_transport.h"

#include "irq_critical.h"
#include "lib/phy/bsp_uart.h"

#include <string.h>

enum { RX_SIZE = 256U, TX_SIZE = 512U, TX_CHUNK = 128U, RESTART_INTERVAL_MS = 10U };

static uint8_t rx_buffer[RX_SIZE];
static uint8_t tx_buffer[TX_SIZE];
static volatile uint32_t produced;
static volatile uint16_t last_position;
static volatile bool rx_running;
static volatile bool rx_gap;
static volatile bool restart_requested;
static volatile bool tx_complete;
static volatile Uart1TransportStats stats;

static uint32_t consumed;
static uint32_t readable;
static uint32_t tx_head;
static uint32_t tx_tail;
static uint16_t tx_in_flight;
static uint32_t last_restart;

static void SampleRx(void)
{
    if (!rx_running)
    {
        return;
    }

    // NDTR can report either 0 or RX_SIZE when the DMA reloads.
    const uint16_t position = (uint16_t)((RX_SIZE - BSP_UART1_RxRemaining()) & (RX_SIZE - 1U));
    produced += ((uint32_t)position - last_position) & (RX_SIZE - 1U);
    last_position = position;
    const uint32_t pending = produced - consumed;
    if (pending > stats.rx_high_water)
    {
        stats.rx_high_water = pending;
    }
}

static bool StartRx(void)
{
    const uint32_t mask = IRQ_Save();
    // A new DMA transfer writes to buffer index zero. Reset both cursors.
    last_position = 0U;
    produced = 0U;
    consumed = 0U;
    readable = 0U;
    rx_running = BSP_UART1_StartRx(rx_buffer, RX_SIZE);
    const bool ok = rx_running;
    IRQ_Restore(mask);
    return ok;
}

bool TRANSPORT_UART1_Init(void)
{
    return BSP_UART1_Init() && StartRx();
}

void TRANSPORT_UART1_OnRxEvent(void)
{
    const uint32_t mask = IRQ_Save();
    SampleRx();
    IRQ_Restore(mask);
}

void TRANSPORT_UART1_OnRxGap(void)
{
    const uint32_t mask = IRQ_Save();
    if (rx_running && !rx_gap)
    {
        stats.rx_overflow++;
        rx_gap = true;
    }
    IRQ_Restore(mask);
}

void TRANSPORT_UART1_OnTxComplete(void)
{
    tx_complete = true;
}

void TRANSPORT_UART1_OnError(uint32_t errors)
{
    const uint32_t mask = IRQ_Save();
    stats.uart_overrun += (errors & UART1_ERROR_OVERRUN) != 0U;
    stats.framing += (errors & UART1_ERROR_FRAMING) != 0U;
    stats.noise += (errors & UART1_ERROR_NOISE) != 0U;
    stats.parity += (errors & UART1_ERROR_PARITY) != 0U;
    stats.dma_error += (errors & UART1_ERROR_DMA) != 0U;
    rx_running = false;
    rx_gap = true;
    restart_requested = true;
    IRQ_Restore(mask);
}

// Called under the same lock as SampleRx so the IRQ cannot change the snapshot.
static bool DiscardOnGap(uint32_t start)
{
    if (!rx_gap && produced - start <= RX_SIZE)
    {
        return false;
    }
    if (!rx_gap)
    {
        stats.rx_overflow++;
    }
    consumed = produced;
    readable = produced;
    rx_gap = false;
    return true;
}

uint16_t TRANSPORT_UART1_Read(uint8_t *data, uint16_t limit, bool *discontinuity)
{
    uint32_t mask = IRQ_Save();
    SampleRx();
    const uint32_t start = consumed;
    *discontinuity = DiscardOnGap(start);
    // Tight polling of the DMA write position caused occasional corrupt reads
    // on the board. Consume the previous snapshot from the 1 ms caller.
    const uint32_t available = readable - consumed;
    readable = produced;
    IRQ_Restore(mask);
    if (*discontinuity)
    {
        return 0U;
    }

    const uint16_t count = available > limit ? limit : (uint16_t)available;
    const volatile uint8_t * const source = rx_buffer;
    for (uint16_t i = 0; i < count; i++)
    {
        data[i] = source[(start + i) & (RX_SIZE - 1U)];
    }

    // Verify the copied bytes against SRAM before committing the cursor. A
    // transient read can be retried on the next tick while DMA stays active.
    bool consistent = true;
    for (uint16_t i = 0; i < count; i++)
    {
        if (data[i] != source[(start + i) & (RX_SIZE - 1U)])
        {
            consistent = false;
            break;
        }
    }

    // DMA runs during the copy. Discard these bytes if it passed the original consumer.
    mask = IRQ_Save();
    SampleRx();
    *discontinuity = DiscardOnGap(start);
    if (!*discontinuity && consistent)
    {
        consumed = start + count;
    }
    IRQ_Restore(mask);
    return *discontinuity || !consistent ? 0U : count;
}

bool TRANSPORT_UART1_Send(const uint8_t *data, uint16_t size)
{
    if (size == 0U)
    {
        return false;
    }
    if (size > TX_SIZE - (tx_head - tx_tail))
    {
        stats.tx_full++;
        return false;
    }

    const uint32_t offset = tx_head & (TX_SIZE - 1U);
    const uint32_t contiguous = TX_SIZE - offset;
    const uint32_t first = size < contiguous ? size : contiguous;
    memcpy(tx_buffer + offset, data, first);
    if (first != size)
    {
        memcpy(tx_buffer, data + first, size - first);
    }
    tx_head += size;
    return true;
}

static void Recover(uint32_t now)
{
    if (now - last_restart < RESTART_INTERVAL_MS)
    {
        return;
    }
    last_restart = now;

    // A transmit can stop mid-frame on a DMA fault. Discard queued bytes and
    // let the peer retry instead of sending the remainder of a broken frame.
    stats.tx_discarded += tx_head - tx_tail;
    tx_tail = tx_head;
    tx_in_flight = 0U;
    restart_requested = false;
    const bool stopped = BSP_UART1_Abort();
    tx_complete = false;
    if (!stopped || !StartRx())
    {
        stats.restart_failures++;
        restart_requested = true;
        return;
    }
    stats.recoveries++;
}

void TRANSPORT_UART1_Process(uint32_t now)
{
    if (restart_requested)
    {
        Recover(now);
        return;
    }
    if (tx_complete)
    {
        tx_complete = false;
        tx_tail += tx_in_flight;
        tx_in_flight = 0U;
    }

    const uint32_t pending = tx_head - tx_tail;
    if (tx_in_flight != 0U || pending == 0U)
    {
        return;
    }
    const uint32_t offset = tx_tail & (TX_SIZE - 1U);
    const uint32_t contiguous = TX_SIZE - offset;
    const uint32_t chunk = pending < contiguous ? pending : contiguous;
    tx_in_flight = (uint16_t)(chunk < TX_CHUNK ? chunk : TX_CHUNK);
    if (!BSP_UART1_StartTx(tx_buffer + offset, tx_in_flight))
    {
        TRANSPORT_UART1_OnError(UART1_ERROR_DMA);
    }
}

void TRANSPORT_UART1_GetStats(Uart1TransportStats *out)
{
    const uint32_t mask = IRQ_Save();
    *out = stats;
    IRQ_Restore(mask);
}
