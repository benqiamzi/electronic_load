#pragma once

#include <stdint.h>

inline constexpr uint8_t USBD_OK = 0;
extern "C" uint8_t CDC_Transmit_FS(uint8_t *data, uint16_t length);
