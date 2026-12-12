#ifndef FRONT_PANEL_KEYPAD_H
#define FRONT_PANEL_KEYPAD_H

#include <stdint.h>

void Keypad_Init(uint32_t now);
void Keypad_Process(uint32_t now);

// A pressed bit is indexed by row * 4 + col, using the PCB net numbers.
uint16_t Keypad_Pressed(void);

#endif
