#ifndef FRONT_PANEL_HMI_H
#define FRONT_PANEL_HMI_H

#include <stdbool.h>
#include <stdint.h>

enum { HMI_FIELD_COUNT = 11, HMI_TELEMETRY_SIZE = 2 + 4 * HMI_FIELD_COUNT };

bool HMI_Init(uint32_t now);
void HMI_Process(uint32_t now);

// Full snapshot: big-endian validity mask followed by 11 signed 32-bit values.
bool HMI_UpdateTelemetry(const uint8_t data[HMI_TELEMETRY_SIZE], uint32_t now);

#endif
