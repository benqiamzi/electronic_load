#include "lib/logic/encoder_logic.h"
#include "lib/phy/bsp_uart.h"
#include "lib/phy/buzzer_timing.h"
#include "lib/proto/protocol.h"
#include "lib/transport/uart1_transport.h"

#include <assert.h>
#include <stdio.h>
#include <string.h>

static uint8_t *dma_rx;
static const uint8_t *dma_tx;
static uint16_t rx_size;
static uint16_t rx_position;
static uint16_t tx_size;
static bool fail_start;

bool BSP_UART1_Init(void) { return true; }

bool BSP_UART1_StartRx(uint8_t *data, uint16_t size)
{
    if (fail_start)
    {
        fail_start = false;
        return false;
    }
    dma_rx = data;
    rx_size = size;
    rx_position = 0;
    return true;
}

bool BSP_UART1_StartTx(uint8_t *data, uint16_t size)
{
    assert(dma_tx == NULL);
    dma_tx = data;
    tx_size = size;
    return true;
}

bool BSP_UART1_Abort(void)
{
    dma_tx = NULL;
    return true;
}

uint16_t BSP_UART1_RxRemaining(void) { return (uint16_t)(rx_size - rx_position); }

static void WriteRx(const uint8_t *data, uint16_t size)
{
    for (uint16_t i = 0; i < size; i++)
    {
        dma_rx[rx_position++] = data[i];
        if (rx_position == rx_size)
        {
            rx_position = 0;
            TRANSPORT_UART1_OnRxEvent();
        }
        else if (rx_position == rx_size / 2U)
        {
            TRANSPORT_UART1_OnRxEvent();
        }
    }
}

static void CheckPwm(void)
{
    BuzzerPwm p;
    assert(Buzzer_CalculatePwm(12000000U, 3000U, 50U, &p));
    assert(p.prescaler == 0U && p.period == 3999U && p.compare == 2000U);
    assert(Buzzer_CalculatePwm(8000000U, 3000U, 50U, &p));
    assert(p.prescaler == 0U && p.period == 2666U && p.compare == 1334U);
    assert(Buzzer_CalculatePwm(12000000U, 20U, 100U, &p));
    assert(p.prescaler > 0U && p.compare == (uint32_t)p.period + 1U);
    assert(!Buzzer_CalculatePwm(8000000U, 0U, 50U, &p));
    assert(!Buzzer_CalculatePwm(8000000U, 3000U, 101U, &p));
    assert(!Buzzer_CalculatePwm(8000000U, 8000000U, 50U, &p));
}

static void Expect(EncoderLogic *logic, EncoderEventType type, uint16_t steps)
{
    EncoderEvent event;
    assert(EncoderLogic_GetEvent(logic, &event));
    assert(event.type == type && event.steps == steps);
}

static void CheckEncoder(void)
{
    EncoderLogic logic;
    EncoderEvent event;
    EncoderLogic_Init(&logic, 65534U, 2U, 1, 0U);
    EncoderLogic_Process(&logic, 1U, 65535U, false, false, 0U);
    assert(!EncoderLogic_GetEvent(&logic, &event));
    EncoderLogic_Process(&logic, 2U, 2U, false, false, 0U);
    Expect(&logic, ENCODER_EVENT_CW, 2U);
    EncoderLogic_Process(&logic, 3U, 65534U, false, false, 0U);
    Expect(&logic, ENCODER_EVENT_CCW, 2U);
    assert(logic.raw_position == 0U);

    // The initial pulse bounces. Only the second falling edge starts a stable press.
    EncoderLogic_Process(&logic, 5U, 65534U, true, true, 5U);
    EncoderLogic_Process(&logic, 6U, 65534U, false, false, 0U);
    EncoderLogic_Process(&logic, 7U, 65534U, true, true, 7U);
    EncoderLogic_Process(&logic, 21U, 65534U, true, false, 0U);
    assert(!EncoderLogic_GetEvent(&logic, &event));
    EncoderLogic_Process(&logic, 22U, 65534U, true, false, 0U);
    Expect(&logic, ENCODER_EVENT_PRESS, 0U);
    EncoderLogic_Process(&logic, 40U, 65534U, false, false, 0U);
    EncoderLogic_Process(&logic, 55U, 65534U, false, false, 0U);
    Expect(&logic, ENCODER_EVENT_RELEASE, 0U);
    Expect(&logic, ENCODER_EVENT_CLICK, 0U);

    const uint32_t press = UINT32_MAX - 10U;
    EncoderLogic_Init(&logic, 50U, 0U, -1, press);
    EncoderLogic_Process(&logic, press, 54U, true, true, press);
    EncoderLogic_Process(&logic, press + 15U, 55U, true, false, 0U);
    Expect(&logic, ENCODER_EVENT_PRESS, 0U);
    assert(logic.raw_position == 5U);
    EncoderLogic_Process(&logic, press + 800U, 55U, true, false, 0U);
    Expect(&logic, ENCODER_EVENT_LONG_PRESS, 0U);
    EncoderLogic_Process(&logic, press + 810U, 55U, false, false, 0U);
    EncoderLogic_Process(&logic, press + 825U, 55U, false, false, 0U);
    Expect(&logic, ENCODER_EVENT_RELEASE, 0U);
    assert(!EncoderLogic_GetEvent(&logic, &event));

    EncoderLogic_Init(&logic, 0U, 4U, -1, 0U);
    EncoderLogic_Process(&logic, 1U, 65532U, false, false, 0U);
    Expect(&logic, ENCODER_EVENT_CW, 1U);
    EncoderLogic_Process(&logic, 2U, 0U, false, false, 0U);
    Expect(&logic, ENCODER_EVENT_CCW, 1U);
    assert(logic.raw_position == 0U);
}

static P2ParseResult Feed(P2Parser *parser, const uint8_t *bytes, uint16_t count, uint32_t now)
{
    P2ParseResult result = P2_PARSE_NONE;
    for (uint16_t i = 0; i < count; i++)
    {
        result = P2Protocol_Feed(parser, bytes[i], now);
    }
    return result;
}

static void CheckProtocol(void)
{
    assert(P2Protocol_Crc16((const uint8_t *)"123456789", 9U) == 0x29B1U);
    uint8_t payload[P2_MAX_DATA];
    memset(payload, 0xAA, sizeof(payload));
    payload[1] = 0x55U;
    uint8_t frame[P2_MAX_FRAME];
    const uint16_t size = P2Protocol_Encode(P2_CMD_PING, payload, sizeof(payload), frame);
    assert(size == P2_MAX_FRAME);
    P2Parser parser = {0};
    assert(P2Protocol_Feed(&parser, 0xAAU, 1U) == P2_PARSE_NONE);
    assert(Feed(&parser, frame, 15U, 3U) == P2_PARSE_NONE);
    assert(P2Protocol_CheckTimeout(&parser, 14U) == P2_PARSE_NONE);
    assert(Feed(&parser, frame + 15, (uint16_t)(size - 15U), 15U) == P2_PARSE_FRAME);
    assert(parser.frame.length == sizeof(payload) &&
           memcmp(parser.frame.data, payload, sizeof(payload)) == 0);
    frame[11] ^= 1U;
    assert(Feed(&parser, frame, size, 16U) == P2_PARSE_BAD_CRC);
    const uint8_t bad[] = {0xAA, 0x55, 0x12, 65};
    assert(Feed(&parser, bad, sizeof(bad), 17U) == P2_PARSE_BAD_LENGTH);
    assert(parser.frame.command == 0x12U);
    assert(Feed(&parser, frame, 3U, UINT32_MAX - 20U) == P2_PARSE_NONE);
    assert(P2Protocol_CheckTimeout(&parser, 29U) == P2_PARSE_TIMEOUT);
    frame[11] ^= 1U;
    assert(Feed(&parser, frame, size, 30U) == P2_PARSE_FRAME);
    assert(Feed(&parser, frame, size, 31U) == P2_PARSE_FRAME);
}

static void DrainTx(const uint8_t *expected, uint16_t count)
{
    for (uint16_t sent = 0; sent < count;)
    {
        TRANSPORT_UART1_Process(1U);
        assert(dma_tx != NULL && tx_size <= count - sent);
        assert(memcmp(dma_tx, expected + sent, tx_size) == 0);
        sent = (uint16_t)(sent + tx_size);
        dma_tx = NULL;
        TRANSPORT_UART1_OnTxComplete();
    }
    TRANSPORT_UART1_Process(1U);
    assert(dma_tx == NULL);
}

static void CheckTransport(void)
{
    uint8_t input[512], output[256];
    for (unsigned i = 0; i < sizeof(input); i++)
    {
        input[i] = (uint8_t)(i * 11U);
    }
    assert(TRANSPORT_UART1_Init());
    WriteRx(input, 190U);
    TRANSPORT_UART1_OnRxEvent();
    TRANSPORT_UART1_OnRxEvent();
    bool gap;
    assert(TRANSPORT_UART1_Read(output, sizeof(output), &gap) == 0U && !gap);
    assert(TRANSPORT_UART1_Read(output, sizeof(output), &gap) == 190U && !gap);
    assert(memcmp(output, input, 190U) == 0);
    WriteRx(input + 190U, 160U);
    assert(TRANSPORT_UART1_Read(output, sizeof(output), &gap) == 0U && !gap);
    assert(TRANSPORT_UART1_Read(output, sizeof(output), &gap) == 160U && !gap);
    assert(memcmp(output, input + 190U, 160U) == 0);
    assert(TRANSPORT_UART1_Read(output, sizeof(output), &gap) == 0U && !gap);

    WriteRx(input, 300U);
    assert(TRANSPORT_UART1_Read(output, sizeof(output), &gap) == 0U && gap);
    TRANSPORT_UART1_OnRxGap();
    TRANSPORT_UART1_OnRxGap();
    assert(TRANSPORT_UART1_Read(output, sizeof(output), &gap) == 0U && gap);
    assert(TRANSPORT_UART1_Read(output, sizeof(output), &gap) == 0U && !gap);

    assert(TRANSPORT_UART1_Send(input, 480U));
    assert(!TRANSPORT_UART1_Send(input, 33U));
    DrainTx(input, 480U);
    assert(TRANSPORT_UART1_Send(input + 200U, 300U));
    DrainTx(input + 200U, 300U);

    assert(TRANSPORT_UART1_Send(input, 60U));
    TRANSPORT_UART1_Process(1U);
    assert(dma_tx != NULL);
    TRANSPORT_UART1_OnError(UART1_ERROR_OVERRUN | UART1_ERROR_NOISE |
                            UART1_ERROR_FRAMING | UART1_ERROR_DMA);
    fail_start = true;
    TRANSPORT_UART1_Process(10U);
    TRANSPORT_UART1_Process(20U);
    assert(TRANSPORT_UART1_Read(output, sizeof(output), &gap) == 0U && gap);
    // Simulate observing the cursor before the DMA byte is readable in SRAM.
    uint8_t stale = (uint8_t)~input[0];
    WriteRx(&stale, 1U);
    assert(TRANSPORT_UART1_Read(output, sizeof(output), &gap) == 0U && !gap);
    dma_rx[0] = input[0];
    assert(TRANSPORT_UART1_Read(output, sizeof(output), &gap) == 1U && !gap);
    assert(output[0] == input[0]);

    Uart1TransportStats stats;
    TRANSPORT_UART1_GetStats(&stats);
    assert(stats.rx_overflow == 2U && stats.rx_high_water >= 300U);
    assert(stats.dma_error == 1U && stats.uart_overrun == 1U && stats.framing == 1U && stats.noise == 1U);
    assert(stats.tx_full == 1U && stats.tx_discarded == 60U);
    assert(stats.recoveries == 1U && stats.restart_failures == 1U);
}

int main(void)
{
    CheckPwm();
    CheckEncoder();
    CheckProtocol();
    CheckTransport();
    puts("P2 PWM, encoder, protocol, and transport tests passed.");
    return 0;
}
