# P1 Bring-up Acceptance Checklist

## 1. Build

- [ ] Install ARM GNU Toolchain (`arm-none-eabi-gcc`, `objcopy`, `size`).
- [ ] Install CMake 3.22+ and Ninja.
- [ ] If `Drivers/` is missing, run `scripts/bootstrap.ps1` on Windows or `scripts/bootstrap.sh` on Linux/macOS.
- [ ] Run `cmake --preset Debug`.
- [ ] Run `cmake --build --preset Debug`.
- [ ] Confirm `.elf`, `.hex`, `.bin` and `.map` are generated under `build/Debug/`.

## 2. Power and SWD

- [ ] Check +5 V input and +3V3 rail before inserting/programming the MCU.
- [ ] Connect SWDIO = PA13, SWCLK = PA14, NRST = PF2, GND and 3.3 V VTref.
- [ ] Program `USB_PD_Tester_FrontPanel_P1.hex` with the selected SWD programmer.
- [ ] Confirm the debugger can halt and resume the Cortex-M0+ core.

## 3. LED test

- [ ] LED0 (PA1) lights first.
- [ ] LED1 (PA0) lights next.
- [ ] LED2 (PF3) lights next.
- [ ] The sequence repeats at approximately 300 ms per step.
- [ ] All LEDs are off except the currently selected LED.

If the LEDs behave inverted, first re-check the fabricated LED/resistor orientation against sheet 2; do not silently invert the BSP without checking the PCB.

## 4. UART1 boot log

UART1 connector CN1 on sheet 3:
- Pin 1: +5 V
- Pin 2: UART1_TX (PA2)
- Pin 3: UART1_RX (PA3)
- Pin 4: GND

Serial settings: **115200 baud, 8 data bits, no parity, 1 stop bit (115200 8N1)**.

USB-UART wiring:
- Adapter RXD <- board PA2 / UART1_TX
- Adapter TXD -> board PA3 / UART1_RX
- Adapter GND <-> board GND

Use 3.3 V UART logic. If the instrument board already powers the front panel, do not connect the USB-UART adapter's VCC pin.

Expected messages:
```text
USB-PD Tester - Front Panel
Firmware stage: P1 minimum system
System clock: HSE 12 MHz
UART1: 115200 8N1
P1 ready: GPIO + SysTick + UART1
```

If HSE startup fails, firmware falls back to the internal 8 MHz HSI and reports:
`System clock: HSI 8 MHz (HSE fallback)`.

## 5. P1 scope boundary

P1 verifies only:
- Reset/startup path and vector table.
- 12 MHz HSE clock, with HSI fallback.
- HAL 1 ms SysTick time base.
- LED GPIO outputs.
- UART1 polling transmit.

P1 does not yet implement:
- Matrix keypad scanning.
- EC11 encoder decoding.
- UART2 serial-screen protocol.
- Main-controller application protocol.
- I2C, ADC or external interrupt application logic.
