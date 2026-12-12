#include "lib/app/hmi.h"
#include "lib/phy/bsp_uart2.h"

#include <assert.h>
#include <limits.h>
#include <string.h>

#define END "\xFF\xFF\xFF"
#define V_IN "vIn.txt=\"20.015\"" END
#define I_IN "iIn.txt=\"-1.250\"" END
#define P_IN "pIn.txt=\"25.019\"" END
#define I_SET "iSet.txt=\"0.000\"" END
#define MEASURE V_IN I_IN P_IN I_SET
#define PD "pdV.txt=\"20.000\"" END "pdI.txt=\"3.000\"" END "pdW.txt=\"240.00 W\"" END
#define LIMITS "limV.txt=\"36.00\"" END "limI.txt=\"6.50\"" END \
               "limW.txt=\"110.00\"" END "limT.txt=\"80.00\"" END
#define EMPTY_LIMITS "limV.txt=\"--.--\"" END "limI.txt=\"--.--\"" END \
                     "limW.txt=\"--.--\"" END "limT.txt=\"--.--\"" END

static uint8_t rx[16];
static uint8_t rx_size;
static bool rx_gap;
static char tx[256];
static size_t tx_size;

bool BSP_UART2_Init(void)
{
    rx_size = 0U;
    rx_gap = false;
    tx_size = 0U;
    return true;
}

uint8_t BSP_UART2_Read(uint8_t *data, uint8_t limit, bool *gap)
{
    const uint8_t count = rx_size;
    assert(count <= limit);
    memcpy(data, rx, count);
    *gap = rx_gap;
    rx_size = 0U;
    rx_gap = false;
    return count;
}

bool BSP_UART2_TryWrite(uint8_t byte)
{
    assert(tx_size < sizeof(tx));
    tx[tx_size++] = (char)byte;
    return true;
}

static void Feed(const char *data, size_t size)
{
    assert(size <= sizeof(rx));
    assert(rx_size == 0U);
    memcpy(rx, data, size);
    rx_size = (uint8_t)size;
}

static void Pump(uint32_t now)
{
    for (unsigned i = 0U; i < 128U; i++)
    {
        HMI_Process(now);
    }
}

static void Expect(const char *expected)
{
    assert(tx_size == strlen(expected));
    assert(memcmp(tx, expected, tx_size) == 0);
    tx_size = 0U;
}

static void Snapshot(uint8_t payload[HMI_TELEMETRY_SIZE], uint16_t valid)
{
    static const int32_t values[HMI_FIELD_COUNT] = {
        20015, -1250, 25019, 0, 20000, 3000, 24000, 3600, 650, 11000, 8000,
    };
    payload[0] = (uint8_t)(valid >> 8);
    payload[1] = (uint8_t)valid;
    for (unsigned i = 0U; i < HMI_FIELD_COUNT; i++)
    {
        const uint32_t bits = (uint32_t)values[i];
        payload[2U + 4U * i] = (uint8_t)(bits >> 24);
        payload[3U + 4U * i] = (uint8_t)(bits >> 16);
        payload[4U + 4U * i] = (uint8_t)(bits >> 8);
        payload[5U + 4U * i] = (uint8_t)bits;
    }
}

static void CheckPagesAndExpiry(void)
{
    uint8_t payload[HMI_TELEMETRY_SIZE];
    assert(HMI_Init(0));
    Pump(0);
    Expect("sendme" END);
    Snapshot(payload, 0x07FF);
    assert(HMI_UpdateTelemetry(payload, 10));
    Feed("\x66\x00\xFF", 3);
    Pump(10);
    Expect("");
    Feed("\xFF\xFF", 2);
    Pump(11);
    Expect(MEASURE);
    assert(HMI_UpdateTelemetry(payload, 20));
    Pump(20);
    Expect("");
    Feed("\x66\x01" END, 5);
    Pump(21);
    Expect(PD);

    // The flashed protection page only reports its ID after a query.
    Pump(250);
    Expect("sendme" END);
    Feed("\x01" END "\x66\x02" END, 9);
    Pump(253);
    Expect(LIMITS);
    Feed("\x66\x02" END, 5);
    Pump(2900);
    Expect("sendme" END);
    Pump(3020);
    Expect(EMPTY_LIMITS);

    Pump(3900);
    Expect("sendme" END);
    assert(HMI_UpdateTelemetry(payload, 3901));
    Pump(3901);
    Expect("");
    Feed("\x66\x02" END, 5);
    Pump(3910);
    Expect(LIMITS);
}

static void CheckInvalidDataAndReceiveGap(void)
{
    uint8_t payload[HMI_TELEMETRY_SIZE];
    const uint32_t start = UINT32_MAX - 100U;
    assert(HMI_Init(start));
    Pump(start);
    Expect("sendme" END);
    Snapshot(payload, 0x8001);
    assert(!HMI_UpdateTelemetry(payload, start + 1U));
    Snapshot(payload, 0x0001);
    assert(HMI_UpdateTelemetry(payload, start + 1U));
    Feed("\x66\x03" END, 5);
    Pump(start + 2U);
    Expect("");

    Feed("\x66\x00", 2);
    Pump(start + 3U);
    rx_gap = true;
    Pump(start + 4U);
    Expect("sendme" END);
    Feed("\x66\x00" END, 5);
    Pump(start + 5U);
    Expect(V_IN "iIn.txt=\"--.---\"" END "pIn.txt=\"--.---\"" END "iSet.txt=\"--.---\"" END);
    Pump(start + 254U);
    Expect("sendme" END);
}

static void CheckRapidUpdatesDoNotStarveOtherFields(void)
{
    uint8_t payload[HMI_TELEMETRY_SIZE];
    assert(HMI_Init(0));
    Pump(0);
    Expect("sendme" END);
    Snapshot(payload, 0x000F);
    Feed("\x66\x00" END, 5);
    for (unsigned i = 0U; i < 100U; i++)
    {
        payload[5] = (uint8_t)(0x2FU + i);
        assert(HMI_UpdateTelemetry(payload, 1));
        HMI_Process(1);
    }
    tx[tx_size] = '\0';
    assert(strstr(tx, I_IN) != NULL);
    assert(strstr(tx, P_IN) != NULL);
    assert(strstr(tx, I_SET) != NULL);
}

int main(void)
{
    CheckPagesAndExpiry();
    CheckInvalidDataAndReceiveGap();
    CheckRapidUpdatesDoNotStarveOtherFields();
    return 0;
}
