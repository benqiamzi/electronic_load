#include "encoder_logic.h"

enum { DEBOUNCE_MS = 15U, LONG_PRESS_MS = 800U };

static void Queue(EncoderLogic *logic, EncoderEventType type, uint16_t steps)
{
    if (logic->count == ENCODER_QUEUE_CAPACITY)
    {
        logic->dropped_events++;
        return;
    }
    const unsigned write = (logic->read_index + logic->count) % ENCODER_QUEUE_CAPACITY;
    logic->events[write] = (EncoderEvent){.type = type, .steps = steps};
    logic->count++;
}

void EncoderLogic_Init(EncoderLogic *logic, uint16_t counter, uint16_t counts_per_detent,
                       int8_t direction, uint32_t now)
{
    *logic = (EncoderLogic){
        .last_count = counter,
        .counts_per_detent = counts_per_detent,
        .direction = direction < 0 ? -1 : 1,
        .candidate_since = now,
    };
}

static void ProcessCount(EncoderLogic *logic, uint16_t counter)
{
    const uint16_t wrapped = (uint16_t)(counter - logic->last_count);
    const int32_t delta = wrapped <= INT16_MAX ? wrapped : (int32_t)wrapped - 65536;
    logic->last_count = counter;
    logic->raw_position += (uint32_t)delta;
    if (logic->counts_per_detent == 0U)
    {
        return;
    }

    logic->partial += delta * logic->direction;
    const int32_t steps = logic->partial / logic->counts_per_detent;
    logic->partial -= steps * logic->counts_per_detent;
    if (steps != 0)
    {
        Queue(logic, steps > 0 ? ENCODER_EVENT_CW : ENCODER_EVENT_CCW,
              (uint16_t)(steps > 0 ? steps : -steps));
    }
}

static void EmitLongPress(EncoderLogic *logic)
{
    logic->long_sent = true;
    Queue(logic, ENCODER_EVENT_LONG_PRESS, 0U);
}

void EncoderLogic_Process(EncoderLogic *logic, uint32_t now, uint16_t counter,
                          bool pressed, bool has_falling_edge, uint32_t falling_tick)
{
    ProcessCount(logic, counter);
    if (pressed != logic->candidate_pressed || (pressed && has_falling_edge))
    {
        logic->candidate_pressed = pressed;
        logic->candidate_since = pressed && has_falling_edge ? falling_tick : now;
    }

    if (logic->candidate_pressed != logic->stable_pressed &&
        now - logic->candidate_since >= DEBOUNCE_MS)
    {
        logic->stable_pressed = logic->candidate_pressed;
        if (logic->stable_pressed)
        {
            logic->pressed_since = logic->candidate_since;
            logic->long_sent = false;
            Queue(logic, ENCODER_EVENT_PRESS, 0U);
        }
        else
        {
            if (!logic->long_sent && logic->candidate_since - logic->pressed_since >= LONG_PRESS_MS)
            {
                EmitLongPress(logic);
            }
            Queue(logic, ENCODER_EVENT_RELEASE, 0U);
            if (!logic->long_sent)
            {
                Queue(logic, ENCODER_EVENT_CLICK, 0U);
            }
        }
    }

    if (logic->stable_pressed && logic->candidate_pressed && !logic->long_sent &&
        now - logic->pressed_since >= LONG_PRESS_MS)
    {
        EmitLongPress(logic);
    }
}

bool EncoderLogic_GetEvent(EncoderLogic *logic, EncoderEvent *event)
{
    if (logic->count == 0U)
    {
        return false;
    }
    *event = logic->events[logic->read_index];
    logic->read_index = (uint8_t)((logic->read_index + 1U) % ENCODER_QUEUE_CAPACITY);
    logic->count--;
    return true;
}
