#ifndef FRONT_PANEL_PROTOCOL_H
#define FRONT_PANEL_PROTOCOL_H

#include <stdint.h>

enum
{
    P2_PROTOCOL_VERSION = 1,
    P2_MAX_DATA = 64,
    P2_FRAME_OVERHEAD = 6,
    P2_MAX_FRAME = P2_MAX_DATA + P2_FRAME_OVERHEAD,
    P2_INTER_BYTE_TIMEOUT_MS = 50,
    P2_CMD_PING = 0x01,
    P2_CMD_STATUS = 0x02,
    P2_CMD_BEEP = 0x03,
    P2_CMD_HMI_TELEMETRY = 0x04,
    P2_ACK = 0x80,
    P2_NACK = 0x81,
    P2_EVENT_INPUT = 0x90,
    P2_EVENT_KEYPAD = 0x91,
    P2_KEYPAD_PRESS = 1,
    P2_KEYPAD_RELEASE = 2
};

typedef enum
{
    P2_PARSE_NONE = 0,
    P2_PARSE_FRAME,
    P2_PARSE_BAD_LENGTH,
    P2_PARSE_BAD_CRC,
    P2_PARSE_TIMEOUT
} P2ParseResult;

enum
{
    P2_NACK_UNKNOWN_CMD = 1,
    P2_NACK_LENGTH,
    P2_NACK_CRC,
    P2_NACK_TIMEOUT,
    P2_NACK_RANGE,
    P2_NACK_UNAVAILABLE
};

typedef struct
{
    uint8_t command;
    uint8_t length;
    uint8_t data[P2_MAX_DATA];
} P2Frame;

typedef struct
{
    P2Frame frame;
    uint32_t previous_byte;
    uint16_t crc;
    uint16_t frame_crc;
    uint8_t state;
    uint8_t index;
} P2Parser;

uint16_t P2Protocol_Crc16(const uint8_t *data, uint16_t count);
uint16_t P2Protocol_Encode(uint8_t command, const uint8_t *data, uint8_t size,
                           uint8_t output[P2_MAX_FRAME]);
void P2Protocol_Reset(P2Parser *parser);
P2ParseResult P2Protocol_Feed(P2Parser *parser, uint8_t byte, uint32_t now);
P2ParseResult P2Protocol_CheckTimeout(P2Parser *parser, uint32_t now);

#endif
