#include "bsp_keypad.h"

#include "board_pins.h"

typedef struct
{
    GPIO_TypeDef *port;
    uint16_t pin;
} KeypadPin;

static const KeypadPin rows[KEYPAD_ROWS] = {
    {KEY_ROW0_GPIO_Port, KEY_ROW0_Pin},
    {KEY_ROW1_GPIO_Port, KEY_ROW1_Pin},
    {KEY_ROW2_GPIO_Port, KEY_ROW2_Pin},
    {KEY_ROW3_GPIO_Port, KEY_ROW3_Pin},
};

static const KeypadPin columns[KEYPAD_COLS] = {
    {KEY_COL0_GPIO_Port, KEY_COL0_Pin},
    {KEY_COL1_GPIO_Port, KEY_COL1_Pin},
    {KEY_COL2_GPIO_Port, KEY_COL2_Pin},
    {KEY_COL3_GPIO_Port, KEY_COL3_Pin},
};

static uint8_t active_row = KEYPAD_ROWS;

void BSP_Keypad_Init(void)
{
    __HAL_RCC_GPIOA_CLK_ENABLE();
    __HAL_RCC_GPIOB_CLK_ENABLE();

    GPIO_InitTypeDef gpio = {
        .Mode = GPIO_MODE_OUTPUT_OD,
        .Pull = GPIO_NOPULL,
        .Speed = GPIO_SPEED_FREQ_LOW,
    };
    for (unsigned row = 0U; row < KEYPAD_ROWS; row++)
    {
        // Set the output latch before enabling open drain so the row starts released.
        gpio.Pin = rows[row].pin;
        HAL_GPIO_WritePin(rows[row].port, gpio.Pin, GPIO_PIN_SET);
        HAL_GPIO_Init(rows[row].port, &gpio);
    }
    active_row = KEYPAD_ROWS;

    gpio.Mode = GPIO_MODE_INPUT;
    gpio.Pull = GPIO_PULLUP;
    for (unsigned col = 0U; col < KEYPAD_COLS; col++)
    {
        gpio.Pin = columns[col].pin;
        HAL_GPIO_Init(columns[col].port, &gpio);
    }
}

void BSP_Keypad_SelectRow(uint8_t row)
{
    if (active_row < KEYPAD_ROWS)
    {
        HAL_GPIO_WritePin(rows[active_row].port, rows[active_row].pin, GPIO_PIN_SET);
    }
    HAL_GPIO_WritePin(rows[row].port, rows[row].pin, GPIO_PIN_RESET);
    active_row = row;
}

uint8_t BSP_Keypad_ReadColumns(void)
{
    uint8_t pressed = 0U;
    for (unsigned col = 0U; col < KEYPAD_COLS; col++)
    {
        if (HAL_GPIO_ReadPin(columns[col].port, columns[col].pin) == GPIO_PIN_RESET)
        {
            pressed |= (uint8_t)(1U << col);
        }
    }
    return pressed;
}
