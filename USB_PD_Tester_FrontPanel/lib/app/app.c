#include "app.h"

#include "lib/phy/bsp_board.h"
#include "lib/phy/buzzer.h"
#include "lib/phy/encoder.h"
#include "lib/logic/encoder_logic.h"
#include "lib/phy/bsp_uart.h"

static EncoderLogic encoder;
static uint32_t last_encoder_sample;

static void App_SampleEncoder(uint32_t now)
{
    if (now != last_encoder_sample)
    {
        last_encoder_sample = now;
        uint32_t edge_tick = 0U;
        const bool edge = BSP_Encoder_TakeFallingEdge(&edge_tick);
        EncoderLogic_Process(&encoder, now, BSP_Encoder_Count(), BSP_Encoder_ButtonPressed(), edge, edge_tick);
    }
}

static void App_PrintBootInfo(SystemClockSource clock_source)
{
    BSP_UART1_WriteString("\r\nUSB-PD Tester - Front Panel\r\n");
    BSP_UART1_WriteString("Firmware stage: P1 minimum system\r\n");

    if (clock_source == SYSTEM_CLOCK_HSE_12MHZ)
    {
        BSP_UART1_WriteString("System clock: HSE 12 MHz\r\n");
    }
    else
    {
        BSP_UART1_WriteString("System clock: HSI 8 MHz (HSE fallback)\r\n");
    }

    BSP_UART1_WriteString("UART1: 115200 8N1\r\n");
    BSP_UART1_WriteString("P1 ready: GPIO + SysTick + UART1\r\n");
}

_Noreturn void App_Run(SystemClockSource clock_source)
{
    uint32_t last_led_tick;
    uint8_t led_index = (uint8_t)BSP_LED_1;

    BSP_Buzzer_Set(false);
    App_PrintBootInfo(clock_source);

    BSP_LED_AllOff();
    BSP_LED_Set(BSP_LED_0, true);
    last_led_tick = HAL_GetTick();
    EncoderLogic_Init(&encoder, BSP_Encoder_Count(), P2_ENCODER_COUNTS_PER_DETENT,
                      P2_ENCODER_DIRECTION, last_led_tick);
    last_encoder_sample = last_led_tick;

    while (1)
    {
        uint32_t now = HAL_GetTick();
        BSP_Buzzer_Process(now);
        App_SampleEncoder(now);
        EncoderEvent event;
        while (EncoderLogic_GetEvent(&encoder, &event))
        {
            if (event.type == ENCODER_EVENT_CLICK)
            {
                (void)BSP_Buzzer_Beep(3000U, 50U, 35U);
            }
        }

        if ((uint32_t)(now - last_led_tick) >= 300U)
        {
            last_led_tick = now;

            BSP_LED_AllOff();
            BSP_LED_Set((BSP_LED_Id)led_index, true);

            led_index++;
            if (led_index >= (uint8_t)BSP_LED_COUNT)
            {
                led_index = 0U;
            }
        }
    }
}
