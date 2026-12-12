#include "keypad.h"

#include "lib/phy/bsp_keypad.h"

enum { ROW_INTERVAL_MS = 2U, DEBOUNCE_MS = 20U, COL_MASK = (1U << KEYPAD_COLS) - 1U };

static uint32_t last_scan;
static uint32_t changed_at[KEYPAD_KEYS];
static uint16_t scan;
static uint16_t candidate;
static uint16_t stable;
static uint8_t row;

static uint16_t FilterGhosts(uint16_t raw)
{
    uint16_t ambiguous = 0U;
    for (unsigned first = 0U; first < KEYPAD_ROWS; first++)
    {
        const unsigned first_shift = first * KEYPAD_COLS;
        for (unsigned second = first + 1U; second < KEYPAD_ROWS; second++)
        {
            const unsigned second_shift = second * KEYPAD_COLS;
            const unsigned shared = (raw >> first_shift) & (raw >> second_shift) & COL_MASK;
            if (shared != 0U && (shared & (shared - 1U)) != 0U)
            {
                // A diode-free rectangle cannot distinguish three corners from four.
                ambiguous |= (uint16_t)((shared << first_shift) | (shared << second_shift));
            }
        }
    }
    return (uint16_t)((raw & ~ambiguous) | (stable & ambiguous));
}

static void Debounce(uint32_t now)
{
    const uint16_t raw = FilterGhosts(scan);
    const uint16_t changed = raw ^ candidate;
    const uint16_t unsettled = raw ^ stable;
    candidate = raw;
    for (unsigned i = 0U; i < KEYPAD_KEYS; i++)
    {
        const uint16_t bit = (uint16_t)(1U << i);
        if ((changed & bit) != 0U)
        {
            changed_at[i] = now;
        }
        else if ((unsettled & bit) != 0U && now - changed_at[i] >= DEBOUNCE_MS)
        {
            stable ^= bit;
        }
    }
}

void Keypad_Init(uint32_t now)
{
    last_scan = now;
    scan = 0U;
    candidate = 0U;
    stable = 0U;
    row = KEYPAD_ROWS - 1U;
    BSP_Keypad_Init();
    BSP_Keypad_SelectRow(row);
}

void Keypad_Process(uint32_t now)
{
    if (now - last_scan < ROW_INTERVAL_MS)
    {
        return;
    }
    last_scan = now;
    scan |= (uint16_t)((unsigned)BSP_Keypad_ReadColumns() << (row * KEYPAD_COLS));
    if (row == 0U)
    {
        Debounce(now);
        scan = 0U;
        row = KEYPAD_ROWS - 1U;
    }
    else
    {
        row--;
    }
    BSP_Keypad_SelectRow(row);
}

uint16_t Keypad_Pressed(void)
{
    return stable;
}
