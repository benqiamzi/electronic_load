/**
  ******************************************************************************
  * @file    main.c
  * @author  MCU Application Team
  * @brief   Main program body
  ******************************************************************************
  * @attention
  *
  * <h2><center>&copy; Copyright (c) 2023 Puya Semiconductor Co.
  * All rights reserved.</center></h2>
  *
  * This software component is licensed by Puya under BSD 3-Clause license,
  * the "License"; You may not use this file except in compliance with the
  * License. You may obtain a copy of the License at:
  *                        opensource.org/licenses/BSD-3-Clause
  *
  ******************************************************************************
  * @attention
  *
  * <h2><center>&copy; Copyright (c) 2016 STMicroelectronics.
  * All rights reserved.</center></h2>
  *
  * This software component is licensed by ST under BSD 3-Clause license,
  * the "License"; You may not use this file except in compliance with the
  * License. You may obtain a copy of the License at:
  *                        opensource.org/licenses/BSD-3-Clause
  *
  ******************************************************************************
  */

#include "main.h"
#include "system_clock.h"
#include "lib/app/app.h"
#include "lib/app/hmi.h"
#include "lib/phy/bsp_board.h"
#include "lib/phy/buzzer.h"
#include "lib/phy/encoder.h"
#include "lib/transport/uart1_transport.h"

void Error_Handler(void)
{
    BSP_Buzzer_Stop();
    BSP_LED_AllOff();
    uint32_t previous = HAL_GetTick();
    bool on = false;
    while (1)
    {
        const uint32_t now = HAL_GetTick();
        if (now - previous >= 150U)
        {
            previous = now;
            on = !on;
            BSP_LED_Set(BSP_LED_0, on);
        }
        __WFI();
    }
}

int main(void)
{
    SystemClockSource clock_source;

    HAL_Init();

    /* Bring up safe GPIO levels before switching clocks or enabling UART. */
    BSP_Board_GPIO_Init();

    clock_source = SystemClock_Config();
    if (clock_source == SYSTEM_CLOCK_ERROR)
    {
        Error_Handler();
    }

    if (!BSP_Buzzer_Init() || !BSP_Encoder_Init() || !TRANSPORT_UART1_Init() ||
        !HMI_Init(HAL_GetTick()))
    {
        Error_Handler();
    }

    App_Run(clock_source);
}

#ifdef  USE_FULL_ASSERT
/**
  * @brief  Reports the name of the source file and the source line number
  *         where the assert_param error has occurred.
  * @param  file: pointer to the source file name
  * @param  line: assert_param error line source number
  * @retval None
  */
void assert_failed(uint8_t *file, uint32_t line)
{
  /* User can add his own implementation to report the file name and line number,
     for example: printf("Wrong parameters value: file %s on line %d\r\n", file, line)  */
  /* Infinite loop */
  while (1)
  {
  }
}
#endif /* USE_FULL_ASSERT */

/************************ (C) COPYRIGHT Puya *****END OF FILE******************/
