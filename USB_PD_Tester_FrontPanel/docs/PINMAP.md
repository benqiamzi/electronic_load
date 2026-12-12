# PCB Pin Map — PY32F030K28U6 Front Panel

Source of truth: `SCH_Schematic3_2026-12-10.pdf`, sheet 2 (MCU) and sheet 1 (user interface).
Edit the firmware pin map in [`cmake/pins.cmake`](../cmake/pins.cmake).
CMake generates `generated/board_pins.h` in the selected build directory.

| PCB net | MCU pin | P1 status | Later use |
|---|---|---|---|
| LED0 | PA1 | Configured, active-low chase | Status indication |
| LED1 | PA0 | Configured, active-low chase | Status indication |
| LED2 | PF3 | Configured, active-low chase | Status indication |
| BUZZER_PWM | PB8 | Configured inactive-low | Beeper/PWM |
| UART1_TX | PA2 | Configured, 115200 8N1 | Main controller TX |
| UART1_RX | PA3 | Configured, 115200 8N1 | Main controller RX |
| UART2_TX | PA4 | Reserved | Serial HMI TX, AF9 |
| UART2_RX | PA5 | Reserved | Serial HMI RX, AF9 |
| KEY_ROW0 | PA6 | Reserved | Matrix keypad |
| KEY_ROW1 | PA7 | Reserved | Matrix keypad |
| KEY_ROW2 | PB0 | Reserved | Matrix keypad |
| KEY_ROW3 | PB1 | Reserved | Matrix keypad |
| KEY_COL0 | PA12 | Reserved | Matrix keypad |
| KEY_COL1 | PA11 | Reserved | Matrix keypad |
| KEY_COL2 | PA10 | Reserved | Matrix keypad |
| KEY_COL3 | PA9 | Reserved | Matrix keypad |
| ENC_A | PB4 | Reserved | EC11 phase A |
| ENC_B | PB5 | Reserved | EC11 phase B |
| ENC_SW | PA15 | Reserved | Encoder push switch |
| I2C_SCL | PB6 | Reserved | I2C |
| I2C_SDA | PB7 | Reserved | I2C |
| ADC_IN8 | PB3 | Reserved | ADC input |
| ADC_IN9 | PA8 | Reserved | ADC input |
| INT | PB2 | Reserved | External interrupt |
| SWDIO | PA13 | Kept for debugger | SWD data |
| SWCLK | PA14 | Kept for debugger | SWD clock |
| NRST | PF2 | Hardware reset | Reset |
| BOOT0 | PF4 | Hardware strap | Boot selection |
| HSE OSCIN | PF0 | 12 MHz crystal | HSE input |
| HSE OSCOUT | PF1 | 12 MHz crystal | HSE output |

## Electrical notes

- The three indicator LEDs are connected to +3V3 through series resistors, then to MCU pins. Firmware therefore treats them as **active-low**.
- PB8 drives the base of NPN transistor Q8 through a resistor; PB8 high turns the buzzer on. P1 keeps it off.
- UART1 is 3.3 V logic. Use a 3.3 V USB-UART adapter and common ground.
- P1 deliberately leaves keypad, encoder, UART2/HMI, I2C, ADC and INT pins unconfigured.

## Matrix keypad

The matrix uses the net numbers below. The driver scans ROW3 through ROW0 and reports the electrical row and column to UART1. The selected row is pulled low through an open-drain output. The other rows are released, and all column inputs use pull-ups. A complete scan takes 8 ms on the normal loop and transitions require a stable 20 ms debounce interval sampled across complete scans. The switch matrix has no isolation diodes, so ambiguous rectangles preserve previously debounced states until the combination clears.

| Physical position | COL3 | COL2 | COL1 | COL0 |
| --- | --- | --- | --- | --- |
| ROW3 (top) | SW1 | SW2 | SW3 | SW4 |
| ROW2 | SW5 | SW6 | SW7 | SW8 |
| ROW1 | SW9 | SW10 | SW11 | SW12 |
| ROW0 (bottom) | SW13 | SW14 | SW15 | SW16 |
