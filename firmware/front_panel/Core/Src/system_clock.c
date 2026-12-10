#include "system_clock.h"
#include "py32f0xx_hal.h"

/*
 * PCB crystal: 12 MHz on PF0/PF1.
 * P1 deliberately uses HSE directly (no PLL). This is sufficient for the
 * front-panel UI and keeps the first hardware bring-up clock path simple.
 */
static HAL_StatusTypeDef Clock_UseHSE12MHz(void)
{
    RCC_OscInitTypeDef osc = {0};
    RCC_ClkInitTypeDef clk = {0};

    osc.OscillatorType = RCC_OSCILLATORTYPE_HSE;
    osc.HSEState = RCC_HSE_ON;
    osc.HSEFreq = RCC_HSE_8_16MHz;
    osc.PLL.PLLState = RCC_PLL_OFF;

    if (HAL_RCC_OscConfig(&osc) != HAL_OK)
    {
        return HAL_ERROR;
    }

    clk.ClockType = RCC_CLOCKTYPE_SYSCLK |
                    RCC_CLOCKTYPE_HCLK |
                    RCC_CLOCKTYPE_PCLK1;
    clk.SYSCLKSource = RCC_SYSCLKSOURCE_HSE;
    clk.AHBCLKDivider = RCC_SYSCLK_DIV1;
    clk.APB1CLKDivider = RCC_HCLK_DIV1;

    /* Puya's PY32F030 RCC example specifies latency 0 for clocks <= 24 MHz. */
    return HAL_RCC_ClockConfig(&clk, FLASH_LATENCY_0);
}

static HAL_StatusTypeDef Clock_UseHSI8MHz(void)
{
    RCC_OscInitTypeDef osc = {0};
    RCC_ClkInitTypeDef clk = {0};

    osc.OscillatorType = RCC_OSCILLATORTYPE_HSI;
    osc.HSIState = RCC_HSI_ON;
#if defined(RCC_HSIDIV_SUPPORT)
    osc.HSIDiv = RCC_HSI_DIV1;
#endif
    osc.HSICalibrationValue = RCC_HSICALIBRATION_8MHz;
    osc.PLL.PLLState = RCC_PLL_OFF;

    if (HAL_RCC_OscConfig(&osc) != HAL_OK)
    {
        return HAL_ERROR;
    }

    clk.ClockType = RCC_CLOCKTYPE_SYSCLK |
                    RCC_CLOCKTYPE_HCLK |
                    RCC_CLOCKTYPE_PCLK1;
    clk.SYSCLKSource = RCC_SYSCLKSOURCE_HSI;
    clk.AHBCLKDivider = RCC_SYSCLK_DIV1;
    clk.APB1CLKDivider = RCC_HCLK_DIV1;

    return HAL_RCC_ClockConfig(&clk, FLASH_LATENCY_0);
}

SystemClockSource SystemClock_Config(void)
{
    if (Clock_UseHSE12MHz() == HAL_OK)
    {
        return SYSTEM_CLOCK_HSE_12MHZ;
    }

    /* Keep the board usable for debugging if the crystal/oscillator fails. */
    if (Clock_UseHSI8MHz() == HAL_OK)
    {
        return SYSTEM_CLOCK_HSI_8MHZ;
    }

    return SYSTEM_CLOCK_ERROR;
}
