#include "hmi.h"

#include "lib/phy/bsp_uart2.h"

#include <limits.h>
#include <string.h>

enum
{
    PAGE_COUNT = 3U,
    PAGE_UNKNOWN = PAGE_COUNT,
    QUERY_INTERVAL_MS = 250U,
    SCREEN_TIMEOUT_MS = 1000U,
    TELEMETRY_TIMEOUT_MS = 3000U,
    MAX_TEXT = 8U,
    FIELD_MASK = (1U << HMI_FIELD_COUNT) - 1U,
};

static const struct
{
    const char *name;
    uint8_t decimals;
    bool watts_suffix;
} fields[HMI_FIELD_COUNT] = {
    {"vIn", 3, false}, {"iIn", 3, false}, {"pIn", 3, false}, {"iSet", 3, false},
    {"pdV", 3, false}, {"pdI", 3, false}, {"pdW", 2, true},
    {"limV", 2, false}, {"limI", 2, false}, {"limW", 2, false}, {"limT", 2, false},
};

static const uint16_t page_fields[PAGE_COUNT] = {0x000FU, 0x0070U, 0x0780U};

static struct
{
    int32_t values[HMI_FIELD_COUNT];
    uint32_t last_update;
    uint32_t last_query;
    uint32_t last_report;
    uint16_t valid_fields;
    uint16_t pending_fields;
    uint8_t page;
    uint8_t next_field;
    uint8_t rx_bytes[2];
    uint8_t rx_size;
    uint8_t rx_end;
    char tx[24];
    uint8_t tx_size;
    uint8_t tx_sent;
} hmi;

bool HMI_Init(uint32_t now)
{
    memset(&hmi, 0, sizeof(hmi));
    hmi.page = PAGE_UNKNOWN;
    hmi.last_query = now - QUERY_INTERVAL_MS;
    return BSP_UART2_Init();
}

bool HMI_UpdateTelemetry(const uint8_t data[HMI_TELEMETRY_SIZE], uint32_t now)
{
    const uint16_t valid = ((uint16_t)data[0] << 8) | data[1];
    if ((valid & ~FIELD_MASK) != 0U)
    {
        return false;
    }
    hmi.pending_fields |= hmi.valid_fields ^ valid;
    hmi.last_update = now;
    hmi.valid_fields = valid;
    for (unsigned i = 0U; i < HMI_FIELD_COUNT; i++)
    {
        const uint8_t *bytes = data + 2U + 4U * i;
        const uint32_t raw = ((uint32_t)bytes[0] << 24) | ((uint32_t)bytes[1] << 16) |
                             ((uint32_t)bytes[2] << 8) | bytes[3];
        const int32_t value = raw <= INT32_MAX ? (int32_t)raw : -1 - (int32_t)(UINT32_MAX - raw);
        const uint16_t bit = (uint16_t)(1U << i);
        if ((valid & bit) != 0U && value != hmi.values[i])
        {
            hmi.pending_fields |= bit;
        }
        hmi.values[i] = value;
    }
    return true;
}

static void ForgetPage(uint32_t now)
{
    hmi.page = PAGE_UNKNOWN;
    hmi.last_query = now - QUERY_INTERVAL_MS;
}

static void ReceiveByte(uint8_t byte, uint32_t now)
{
    if (byte != 0xFFU)
    {
        if (hmi.rx_end != 0U)
        {
            // Neither a page report nor a boot notification contains 0xFF in its body.
            hmi.rx_size = sizeof(hmi.rx_bytes) + 1U;
        }
        hmi.rx_end = 0U;
        if (hmi.rx_size < sizeof(hmi.rx_bytes))
        {
            hmi.rx_bytes[hmi.rx_size++] = byte;
        }
        else
        {
            hmi.rx_size = sizeof(hmi.rx_bytes) + 1U;
        }
        return;
    }

    if (++hmi.rx_end != 3U)
    {
        return;
    }
    if (hmi.rx_size == 2U && hmi.rx_bytes[0] == 0x66U && hmi.rx_bytes[1] < PAGE_COUNT)
    {
        const uint8_t page = hmi.rx_bytes[1];
        if (hmi.page != page)
        {
            hmi.pending_fields |= page_fields[page];
            hmi.page = page;
            hmi.next_field = 0U;
        }
        hmi.last_report = now;
    }
    else if (hmi.rx_size == 1U && hmi.rx_bytes[0] == 0x88U)
    {
        ForgetPage(now);
    }
    hmi.rx_size = 0U;
    hmi.rx_end = 0U;
}

static size_t WriteValue(char *out, unsigned field)
{
    const unsigned decimals = fields[field].decimals;
    const bool watts = fields[field].watts_suffix;
    const uint32_t scale = decimals == 3U ? 1000U : 100U;
    const int32_t value = hmi.values[field];
    const bool negative = value < 0;
    const uint32_t magnitude = negative ? 0U - (uint32_t)value : (uint32_t)value;
    uint32_t whole = magnitude / scale;
    char reversed[10];
    size_t digits = 0U;
    do
    {
        reversed[digits++] = (char)('0' + whole % 10U);
        whole /= 10U;
    } while (whole != 0U);

    if ((hmi.valid_fields & (1U << field)) == 0U ||
        digits + 1U + decimals + negative + (watts ? 2U : 0U) > MAX_TEXT)
    {
        const char *placeholder = watts ? "--.-- W" : decimals == 3U ? "--.---" : "--.--";
        const size_t size = strlen(placeholder);
        memcpy(out, placeholder, size);
        return size;
    }

    size_t size = 0U;
    if (negative)
    {
        out[size++] = '-';
    }
    while (digits != 0U)
    {
        out[size++] = reversed[--digits];
    }
    out[size++] = '.';
    for (uint32_t divisor = scale / 10U; divisor != 0U; divisor /= 10U)
    {
        out[size++] = (char)('0' + (magnitude / divisor) % 10U);
    }
    if (watts)
    {
        out[size++] = ' ';
        out[size++] = 'W';
    }
    return size;
}

static void QueueCommand(size_t size)
{
    memset(hmi.tx + size, 0xFF, 3U);
    hmi.tx_size = (uint8_t)(size + 3U);
    hmi.tx_sent = 0U;
}

static void QueueField(unsigned field)
{
    size_t size = strlen(fields[field].name);
    memcpy(hmi.tx, fields[field].name, size);
    memcpy(hmi.tx + size, ".txt=\"", 6U);
    size += 6U;
    size += WriteValue(hmi.tx + size, field);
    hmi.tx[size++] = '"';
    QueueCommand(size);
}

void HMI_Process(uint32_t now)
{
    uint8_t incoming[16];
    bool gap;
    const uint8_t count = BSP_UART2_Read(incoming, sizeof(incoming), &gap);
    if (gap)
    {
        hmi.rx_size = 0U;
        hmi.rx_end = 0U;
        ForgetPage(now);
    }
    for (unsigned i = 0U; i < count; i++)
    {
        ReceiveByte(incoming[i], now);
    }
    if (hmi.valid_fields != 0U && now - hmi.last_update >= TELEMETRY_TIMEOUT_MS)
    {
        hmi.pending_fields |= hmi.valid_fields;
        hmi.valid_fields = 0U;
    }
    if (hmi.page != PAGE_UNKNOWN && now - hmi.last_report >= SCREEN_TIMEOUT_MS)
    {
        ForgetPage(now);
    }

    if (hmi.tx_sent == hmi.tx_size)
    {
        if (now - hmi.last_query >= QUERY_INTERVAL_MS)
        {
            memcpy(hmi.tx, "sendme", 6U);
            QueueCommand(6U);
            hmi.last_query = now;
        }
        else if (hmi.page != PAGE_UNKNOWN)
        {
            const uint16_t visible = hmi.pending_fields & page_fields[hmi.page];
            for (unsigned offset = 0U; visible != 0U && offset < HMI_FIELD_COUNT; offset++)
            {
                const unsigned i = (hmi.next_field + offset) % HMI_FIELD_COUNT;
                const uint16_t bit = (uint16_t)(1U << i);
                if ((visible & bit) != 0U)
                {
                    QueueField(i);
                    hmi.pending_fields &= (uint16_t)~bit;
                    hmi.next_field = (uint8_t)((i + 1U) % HMI_FIELD_COUNT);
                    break;
                }
            }
        }
    }
    if (hmi.tx_sent != hmi.tx_size && BSP_UART2_TryWrite((uint8_t)hmi.tx[hmi.tx_sent]))
    {
        hmi.tx_sent++;
    }
}
