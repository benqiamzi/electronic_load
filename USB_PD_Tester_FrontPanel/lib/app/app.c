#include "app.h"
#include "hmi.h"
#include "py32f0xx_hal.h"

#include "lib/logic/encoder_logic.h"
#include "lib/logic/keypad.h"
#include "lib/phy/bsp_board.h"
#include "lib/phy/bsp_keypad.h"
#include "lib/phy/buzzer.h"
#include "lib/phy/encoder.h"
#include "lib/proto/protocol.h"
#include "lib/transport/uart1_transport.h"

#include <string.h>

static EncoderLogic encoder;
static P2Parser parser;
static uint32_t last_encoder_sample;
static uint32_t detent_position;
static uint16_t reported_keys;
static const BSP_LED_Id leds_left_to_right[BSP_LED_COUNT] = {BSP_LED_0, BSP_LED_1, BSP_LED_2};

static bool SendFrame(uint8_t command, const uint8_t *data, uint8_t size)
{
    uint8_t encoded[P2_MAX_FRAME];
    const uint16_t length = P2Protocol_Encode(command, data, size, encoded);
    return length != 0U && TRANSPORT_UART1_Send(encoded, length);
}

static void SendNack(uint8_t command, uint8_t reason)
{
    const uint8_t payload[] = {command, reason};
    SendFrame(P2_NACK, payload, sizeof(payload));
}

static void WriteU32(uint8_t *out, uint32_t value)
{
    out[0] = (uint8_t)(value >> 24);
    out[1] = (uint8_t)(value >> 16);
    out[2] = (uint8_t)(value >> 8);
    out[3] = (uint8_t)value;
}

static void SendStatus(uint32_t now, SystemClockSource clock)
{
    Uart1TransportStats transport;
    TRANSPORT_UART1_GetStats(&transport);
    const uint32_t words[] = {
        now, encoder.raw_position, detent_position, encoder.dropped_events,
        transport.uart_overrun, transport.framing, transport.noise, transport.parity,
        transport.dma_error, transport.rx_overflow, transport.rx_high_water,
        transport.tx_full, transport.tx_discarded, transport.recoveries, transport.restart_failures,
    };
    uint8_t payload[P2_MAX_DATA] = {
        P2_CMD_STATUS, P2_PROTOCOL_VERSION, clock == SYSTEM_CLOCK_HSE_12MHZ ? 0U : 1U,
        (uint8_t)BSP_Buzzer_Mode(),
    };
    _Static_assert(sizeof(words) + 4U == sizeof(payload), "P2 status layout changed");
    if (encoder.stable_pressed)
    {
        payload[3] |= 0x80U;
    }
    for (unsigned i = 0; i < sizeof(words) / sizeof(words[0]); i++)
    {
        WriteU32(payload + 4U + 4U * i, words[i]);
    }
    SendFrame(P2_ACK, payload, sizeof(payload));
}

static void HandleBeep(const P2Frame *frame)
{
    if (frame->length != 5U)
    {
        SendNack(frame->command, P2_NACK_LENGTH);
        return;
    }
    const uint16_t hz = (uint16_t)((frame->data[0] << 8) | frame->data[1]);
    const uint8_t duty = frame->data[2];
    const uint16_t duration = (uint16_t)((frame->data[3] << 8) | frame->data[4]);
    if (hz < 20U || hz > 20000U || duty == 0U || duty > 100U || duration == 0U || duration > 5000U)
    {
        SendNack(frame->command, P2_NACK_RANGE);
    }
    else if (!BSP_Buzzer_Beep(hz, duty, duration))
    {
        SendNack(frame->command, P2_NACK_UNAVAILABLE);
    }
    else
    {
        SendFrame(P2_ACK, &frame->command, 1U);
    }
}

static void Dispatch(const P2Frame *frame, uint32_t now, SystemClockSource clock)
{
    switch (frame->command)
    {
        case P2_CMD_PING:
        {
            if (frame->length >= P2_MAX_DATA)
            {
                SendNack(frame->command, P2_NACK_LENGTH);
                return;
            }
            uint8_t payload[P2_MAX_DATA] = {P2_CMD_PING};
            memcpy(payload + 1, frame->data, frame->length);
            SendFrame(P2_ACK, payload, (uint8_t)(frame->length + 1U));
            break;
        }

        case P2_CMD_STATUS:
            if (frame->length == 0U)
            {
                SendStatus(now, clock);
            }
            else
            {
                SendNack(frame->command, P2_NACK_LENGTH);
            }
            break;

        case P2_CMD_BEEP:
            HandleBeep(frame);
            break;

        case P2_CMD_HMI_TELEMETRY:
            if (frame->length != HMI_TELEMETRY_SIZE)
            {
                SendNack(frame->command, P2_NACK_LENGTH);
            }
            else if (!HMI_UpdateTelemetry(frame->data, now))
            {
                SendNack(frame->command, P2_NACK_RANGE);
            }
            else
            {
                SendFrame(P2_ACK, &frame->command, 1U);
            }
            break;

        default:
            SendNack(frame->command, P2_NACK_UNKNOWN_CMD);
            break;
    }
}

static void ProcessSerial(uint32_t now, SystemClockSource clock)
{
    uint8_t data[64];
    bool discontinuity;
    const uint16_t size = TRANSPORT_UART1_Read(data, sizeof(data), &discontinuity);
    if (P2_ASCII_BOOT_LOG)
    {
        return;
    }
    if (discontinuity)
    {
        P2Protocol_Reset(&parser);
    }
    else if (P2Protocol_CheckTimeout(&parser, now) == P2_PARSE_TIMEOUT)
    {
        SendNack(parser.frame.command, P2_NACK_TIMEOUT);
    }

    for (uint16_t i = 0; i < size; i++)
    {
        switch (P2Protocol_Feed(&parser, data[i], now))
        {
            case P2_PARSE_FRAME:
                Dispatch(&parser.frame, now, clock);
                break;
            case P2_PARSE_BAD_LENGTH:
                SendNack(parser.frame.command, P2_NACK_LENGTH);
                break;
            case P2_PARSE_BAD_CRC:
                SendNack(parser.frame.command, P2_NACK_CRC);
                break;
            default:
                break;
        }
    }
}

static void ProcessKeypad(uint32_t now)
{
    Keypad_Process(now);
    if (P2_ASCII_BOOT_LOG)
    {
        return;
    }
    const uint16_t pressed = Keypad_Pressed();
    const uint16_t changed = pressed ^ reported_keys;
    for (unsigned remaining = KEYPAD_KEYS; changed != 0U && remaining > 0U; remaining--)
    {
        const unsigned i = remaining - 1U;
        const uint16_t bit = (uint16_t)(1U << i);
        if ((changed & bit) == 0U)
        {
            continue;
        }
        const uint8_t payload[] = {
            (pressed & bit) != 0U ? P2_KEYPAD_PRESS : P2_KEYPAD_RELEASE,
            (uint8_t)(i / KEYPAD_COLS), (uint8_t)(i % KEYPAD_COLS),
        };
        if (!SendFrame(P2_EVENT_KEYPAD, payload, sizeof(payload)))
        {
            return;
        }
        reported_keys ^= bit;
    }
}

static void ProcessEncoder(uint32_t now, unsigned *led_index)
{
    if (now == last_encoder_sample)
    {
        return;
    }
    last_encoder_sample = now;
    uint32_t edge_tick = 0U;
    const bool edge = BSP_Encoder_TakeFallingEdge(&edge_tick);
    EncoderLogic_Process(&encoder, now, BSP_Encoder_Count(), BSP_Encoder_ButtonPressed(), edge, edge_tick);

    unsigned next_led = *led_index;
    EncoderEvent event;
    while (EncoderLogic_GetEvent(&encoder, &event))
    {
        switch (event.type)
        {
            case ENCODER_EVENT_CW:
                detent_position += event.steps;
                next_led = (next_led + BSP_LED_COUNT - event.steps % BSP_LED_COUNT) % BSP_LED_COUNT;
                break;
            case ENCODER_EVENT_CCW:
                detent_position -= event.steps;
                next_led = (next_led + event.steps) % BSP_LED_COUNT;
                break;
            case ENCODER_EVENT_CLICK:
                (void)BSP_Buzzer_Beep(3000U, 50U, 35U);
                break;
            case ENCODER_EVENT_LONG_PRESS:
                (void)BSP_Buzzer_Beep(3000U, 50U, 90U);
                break;
            default:
                break;
        }

        if (!P2_ASCII_BOOT_LOG)
        {
            const uint8_t payload[] = {
                (uint8_t)event.type, (uint8_t)(event.steps >> 8), (uint8_t)event.steps,
            };
            SendFrame(P2_EVENT_INPUT, payload, sizeof(payload));
        }
    }

    if (next_led != *led_index)
    {
        BSP_LED_Set(leds_left_to_right[*led_index], false);
        BSP_LED_Set(leds_left_to_right[next_led], true);
        *led_index = next_led;
    }
}

static void WriteBootLog(SystemClockSource clock)
{
    const char *message = clock == SYSTEM_CLOCK_HSE_12MHZ ?
        "P2 front panel: HSE 12 MHz, UART1 115200 8N1\r\n" :
        "P2 front panel: HSI 8 MHz fallback, UART1 115200 8N1\r\n";
    (void)TRANSPORT_UART1_Send((const uint8_t *)message, (uint16_t)strlen(message));
}

_Noreturn void App_Run(SystemClockSource clock_source)
{
    uint32_t last_serial_tick = HAL_GetTick();
    unsigned led_index = 1U;
    EncoderLogic_Init(&encoder, BSP_Encoder_Count(), P2_ENCODER_COUNTS_PER_DETENT,
                      P2_ENCODER_DIRECTION, last_serial_tick);
    last_encoder_sample = last_serial_tick;
    Keypad_Init(last_serial_tick);

    BSP_LED_AllOff();
    BSP_LED_Set(leds_left_to_right[led_index], true);
    if (P2_ASCII_BOOT_LOG)
    {
        WriteBootLog(clock_source);
    }

    while (1)
    {
        const uint32_t now = HAL_GetTick();
        TRANSPORT_UART1_Process(now);
        // At 115200 8N1 the DMA can add at most 12 bytes per millisecond.
        // Batch reads and leave one full tick between observing and copying.
        if (now != last_serial_tick)
        {
            last_serial_tick = now;
            ProcessSerial(now, clock_source);
            ProcessKeypad(now);
        }
        ProcessEncoder(now, &led_index);
        BSP_Buzzer_Process(now);
        HMI_Process(now);
    }
}
