#ifndef ENCODER_LOGIC_H
#define ENCODER_LOGIC_H

#include <stdbool.h>
#include <stdint.h>

typedef enum
{
    ENCODER_EVENT_CW = 1,
    ENCODER_EVENT_CCW,
    ENCODER_EVENT_PRESS,
    ENCODER_EVENT_RELEASE,
    ENCODER_EVENT_CLICK,
    ENCODER_EVENT_LONG_PRESS
} EncoderEventType;

typedef struct
{
    EncoderEventType type;
    uint16_t steps;
} EncoderEvent;

enum { ENCODER_QUEUE_CAPACITY = 8 };

typedef struct
{
    uint32_t raw_position;
    uint32_t dropped_events;
    uint32_t candidate_since;
    uint32_t pressed_since;
    int32_t partial;
    uint16_t last_count;
    uint16_t counts_per_detent;
    int8_t direction;
    bool candidate_pressed;
    bool stable_pressed;
    bool long_sent;
    uint8_t read_index;
    uint8_t count;
    EncoderEvent events[ENCODER_QUEUE_CAPACITY];
} EncoderLogic;

void EncoderLogic_Init(EncoderLogic *logic, uint16_t counter, uint16_t counts_per_detent,
                       int8_t direction, uint32_t now);
void EncoderLogic_Process(EncoderLogic *logic, uint32_t now, uint16_t counter,
                          bool pressed, bool has_falling_edge, uint32_t falling_tick);
bool EncoderLogic_GetEvent(EncoderLogic *logic, EncoderEvent *event);

#endif
