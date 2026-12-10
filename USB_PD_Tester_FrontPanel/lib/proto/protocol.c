#include "protocol.h"

#include <stdbool.h>
#include <string.h>

enum
{
    SOF_FIRST = 0xAA,
    SOF_SECOND = 0x55,
    SEEK_FIRST = 0,
    SEEK_SECOND,
    READ_COMMAND,
    READ_LENGTH,
    READ_DATA,
    READ_CRC_HIGH,
    READ_CRC_LOW
};

static uint16_t ExtendCrc(uint16_t crc, uint8_t byte)
{
    crc ^= (uint16_t)byte << 8;
    for (unsigned bit = 0; bit < 8U; bit++)
    {
        crc = (uint16_t)((crc << 1) ^ ((crc & 0x8000U) ? 0x1021U : 0U));
    }
    return crc;
}

uint16_t P2Protocol_Crc16(const uint8_t *data, uint16_t count)
{
    uint16_t crc = 0xFFFFU;
    for (uint16_t i = 0; i < count; i++)
    {
        crc = ExtendCrc(crc, data[i]);
    }
    return crc;
}

uint16_t P2Protocol_Encode(uint8_t command, const uint8_t *data, uint8_t size,
                           uint8_t output[P2_MAX_FRAME])
{
    if (size > P2_MAX_DATA || (size != 0U && data == NULL))
    {
        return 0U;
    }
    output[0] = SOF_FIRST;
    output[1] = SOF_SECOND;
    output[2] = command;
    output[3] = size;
    if (size != 0U)
    {
        memcpy(output + 4, data, size);
    }
    const uint16_t crc = P2Protocol_Crc16(output + 2, (uint16_t)(2U + size));
    output[4U + size] = (uint8_t)(crc >> 8);
    output[5U + size] = (uint8_t)crc;
    return (uint16_t)(P2_FRAME_OVERHEAD + size);
}

void P2Protocol_Reset(P2Parser *parser)
{
    parser->state = SEEK_FIRST;
}

static void Resync(P2Parser *parser, uint8_t byte)
{
    parser->state = byte == SOF_FIRST ? SEEK_SECOND : SEEK_FIRST;
}

P2ParseResult P2Protocol_Feed(P2Parser *parser, uint8_t byte, uint32_t now)
{
    parser->previous_byte = now;
    switch (parser->state)
    {
        case SEEK_FIRST:
            Resync(parser, byte);
            break;

        case SEEK_SECOND:
            if (byte == SOF_SECOND)
            {
                parser->frame.command = 0U;
                parser->state = READ_COMMAND;
            }
            else
            {
                Resync(parser, byte);
            }
            break;

        case READ_COMMAND:
            parser->frame.command = byte;
            parser->crc = ExtendCrc(0xFFFFU, byte);
            parser->state = READ_LENGTH;
            break;

        case READ_LENGTH:
            if (byte > P2_MAX_DATA)
            {
                Resync(parser, byte);
                return P2_PARSE_BAD_LENGTH;
            }
            parser->frame.length = byte;
            parser->crc = ExtendCrc(parser->crc, byte);
            parser->index = 0U;
            parser->state = byte == 0U ? READ_CRC_HIGH : READ_DATA;
            break;

        case READ_DATA:
            parser->frame.data[parser->index++] = byte;
            parser->crc = ExtendCrc(parser->crc, byte);
            if (parser->index == parser->frame.length)
            {
                parser->state = READ_CRC_HIGH;
            }
            break;

        case READ_CRC_HIGH:
            parser->frame_crc = (uint16_t)byte << 8;
            parser->state = READ_CRC_LOW;
            break;

        case READ_CRC_LOW:
            if ((parser->frame_crc | byte) != parser->crc)
            {
                Resync(parser, byte);
                return P2_PARSE_BAD_CRC;
            }
            P2Protocol_Reset(parser);
            return P2_PARSE_FRAME;

        default:
            P2Protocol_Reset(parser);
            break;
    }
    return P2_PARSE_NONE;
}

P2ParseResult P2Protocol_CheckTimeout(P2Parser *parser, uint32_t now)
{
    if (parser->state == SEEK_FIRST || now - parser->previous_byte < P2_INTER_BYTE_TIMEOUT_MS)
    {
        return P2_PARSE_NONE;
    }

    const bool has_command = parser->state >= READ_LENGTH;
    P2Protocol_Reset(parser);
    return has_command ? P2_PARSE_TIMEOUT : P2_PARSE_NONE;
}
