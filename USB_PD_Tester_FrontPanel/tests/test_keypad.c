#include "lib/logic/keypad.h"
#include "lib/phy/bsp_keypad.h"

#include <assert.h>

#define KEY(row, col) ((uint16_t)(1U << ((row) * KEYPAD_COLS + (col))))

static uint16_t sensed;
static uint8_t selected_row;
static unsigned samples;
static uint32_t now;

void BSP_Keypad_Init(void)
{
    selected_row = KEYPAD_ROWS;
    samples = 0U;
}

void BSP_Keypad_SelectRow(uint8_t row)
{
    assert(row == KEYPAD_ROWS - 1U - samples % KEYPAD_ROWS);
    selected_row = row;
}

uint8_t BSP_Keypad_ReadColumns(void)
{
    assert(selected_row < KEYPAD_ROWS);
    samples++;
    return (uint8_t)((sensed >> (selected_row * KEYPAD_COLS)) & 0x0FU);
}

static void Advance(unsigned ms)
{
    for (unsigned i = 0U; i < ms; i++)
    {
        Keypad_Process(++now);
    }
}

static void TestScanAndDebounce(void)
{
    now = UINT32_MAX - 2U;
    Keypad_Init(now);
    sensed = KEY(3, 3);
    Advance(1);
    assert(samples == 0U && selected_row == 3U);
    Advance(1);
    assert(samples == 1U && selected_row == 2U);
    Advance(14);
    assert(Keypad_Pressed() == 0U);
    sensed = 0U;
    Advance(40);
    assert(Keypad_Pressed() == 0U);

    // SW1 through SW16 in physical reading order.
    for (unsigned sw = 0U; sw < KEYPAD_KEYS; sw++)
    {
        sensed = KEY(3U - sw / 4U, 3U - sw % 4U);
        Advance(40);
        assert(Keypad_Pressed() == sensed);
        sensed = 0U;
        Advance(8);
        assert(Keypad_Pressed() != 0U);
        Advance(32);
        assert(Keypad_Pressed() == 0U);
    }
}

static void TestAmbiguousRectangle(void)
{
    const uint16_t sw1 = KEY(3, 3);
    const uint16_t sw2 = KEY(3, 2);
    const uint16_t sw5 = KEY(2, 3);
    const uint16_t sw6 = KEY(2, 2);
    const uint16_t sw16 = KEY(0, 0);
    Keypad_Init(now);
    sensed = sw1;
    Advance(40);
    assert(Keypad_Pressed() == sw1);

    sensed = sw1 | sw2 | sw5 | sw6 | sw16;
    Advance(40);
    assert(Keypad_Pressed() == (sw1 | sw16));

    sensed = sw2 | sw16;
    Advance(40);
    assert(Keypad_Pressed() == (sw2 | sw16));
}

int main(void)
{
    TestScanAndDebounce();
    TestAmbiguousRectangle();
    return 0;
}
