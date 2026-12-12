#ifndef BSP_KEYPAD_H
#define BSP_KEYPAD_H

#include <stdint.h>

enum { KEYPAD_ROWS = 4, KEYPAD_COLS = 4, KEYPAD_KEYS = KEYPAD_ROWS * KEYPAD_COLS };

void BSP_Keypad_Init(void);
void BSP_Keypad_SelectRow(uint8_t row);

// Active-low inputs, returned as a pressed bit for each electrical COL number.
uint8_t BSP_Keypad_ReadColumns(void);

#endif
