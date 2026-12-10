#ifndef SYSTEM_CLOCK_H
#define SYSTEM_CLOCK_H

typedef enum
{
    SYSTEM_CLOCK_ERROR = 0,
    SYSTEM_CLOCK_HSE_12MHZ,
    SYSTEM_CLOCK_HSI_8MHZ
} SystemClockSource;

SystemClockSource SystemClock_Config(void);

#endif /* SYSTEM_CLOCK_H */
