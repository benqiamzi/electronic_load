# USB-PD Tester — Front Panel Firmware (P1)

Firmware for the PY32F030K28U6 front panel of the electronic load. This module has its own Arm GNU GCC / CMake / Ninja build and SWD image. See the [main-controller firmware](../firmware/README.md) for the STM32F411 build and USB CDC commands.

## 1. Target hardware

| Item | Value |
|---|---|
| MCU | PY32F030K28U6 |
| Core | Arm Cortex-M0+ |
| Flash | 64 KiB |
| SRAM | 8 KiB |
| HSE crystal | 12 MHz, PF0/PF1 |
| P1 system clock | HSE direct at 12 MHz |
| Fallback clock | HSI at 8 MHz |
| Debug | SWD, PA13/PA14, NRST PF2 |
| UART1 | PA2 TX / PA3 RX, 115200 8N1 |

The pin map is frozen to `SCH_Schematic3_2026-12-10.pdf`. See [docs/PINMAP.md](docs/PINMAP.md).

## 2. P1 functionality

- Puya GCC startup file and template `system_py32f0xx.c`.
- Linker script configured for 64 KiB Flash and 8 KiB SRAM.
- HAL initialization and 1 ms SysTick time base.
- GPIO initialization for LED0/LED1/LED2 and buzzer output.
- LED0 -> LED1 -> LED2 running-light test (approximately 300 ms per step).
- UART1 boot log at 115200 8N1.
- HSE startup fallback to HSI if the 12 MHz crystal does not start.

P1 intentionally does not initialize the keypad, encoder, UART2 display, I2C, ADC or external interrupt pins. Those are reserved for later phases.

## 3. Prerequisites

Install and add these tools to `PATH`:

- Git for the Puya SDK bootstrap
- ARM GNU Toolchain (`arm-none-eabi-gcc`, `arm-none-eabi-objcopy`, `arm-none-eabi-size`)
- CMake 3.22 or later
- Ninja
- Visual Studio Code (recommended extensions are listed in `.vscode/extensions.json`)

## 4. Get the Puya SDK

From `USB_PD_Tester_FrontPanel`, use a bootstrap script to fetch the Puya HAL and CMSIS revision recorded in `sdk.lock` into `vendor/`. This is the reproducible build path for a fresh checkout. An existing local `Drivers/` tree remains supported for board development and takes precedence when present. Both dependency directories are ignored by Git.

```powershell
# Windows PowerShell
powershell -NoProfile -ExecutionPolicy Bypass -File .\scripts\bootstrap.ps1
```

```bash
# Linux / macOS
bash scripts/bootstrap.sh
```

SDK repository: [OpenPuya/PY32F0xx_Firmware](https://github.com/OpenPuya/PY32F0xx_Firmware)

The pinned SDK supplies HAL and CMSIS headers and sources. The module tracks its Puya-derived startup, linker, and system initialization files alongside the board code.

## 5. Build

From `USB_PD_Tester_FrontPanel`, configure and build `Debug`.

```bash
cmake --preset Debug
cmake --build --preset Debug
```

To build the size-optimized firmware, use `Release`.

```bash
cmake --preset Release
cmake --build --preset Release
```

Build outputs are written to `build/Debug/` or `build/Release/`.

Expected outputs:
- `USB_PD_Tester_FrontPanel_P1.elf`
- `USB_PD_Tester_FrontPanel_P1.hex`
- `USB_PD_Tester_FrontPanel_P1.bin`
- `USB_PD_Tester_FrontPanel_P1.map`

## 6. VS Code workflow

Open `USB_PD_Tester_FrontPanel` in VS Code. Run **P1: Build Debug** or **P1: Build Release** to configure and build the selected CMake preset. The programming tasks build and use the `Debug` image. For DAPLink, use **P1: openocd download** with the Puya OpenOCD installation on `PATH`. To program the `Release` image, select its HEX file in your SWD programmer.

## 7. Hardware test

See [docs/P1_ACCEPTANCE.md](docs/P1_ACCEPTANCE.md) for the full bring-up checklist.

UART1 is available at CN1:
- Pin 2 = PA2 / UART1_TX
- Pin 3 = PA3 / UART1_RX
- Pin 4 = GND

Use a 3.3 V USB-UART adapter, 115200 8N1, with TX/RX crossed. Do not connect adapter VCC if the board is already powered by the instrument.

## 8. Clock design note

P1 uses the 12 MHz crystal directly as SYSCLK; PLL is disabled. This keeps initial clock bring-up simple. The PY32F030 supports a higher maximum system clock, but increasing it is deferred until the first PCB has passed clock, UART and GPIO verification.

## 9. Directory structure

```text
USB_PD_Tester_FrontPanel/
├── .vscode/
├── Core/
│   ├── Inc/                    # HAL configuration and core headers
│   └── Src/                    # Initialization, clock, and interrupts
├── lib/
│   ├── app/                    # P1 boot log and LED sequence
│   └── phy/                    # Board GPIO and UART1
├── cmake/                      # Toolchain, PY32 sources, and pins.cmake
├── docs/
├── scripts/
├── startup_py32f030xx.s
├── PY32F030x8_FLASH.ld
├── CMakeLists.txt
├── CMakePresets.json
├── sdk.lock
└── README.md
```

## 10. Next development phase

After P1 passes on the fabricated board, P2 should add:
- 4x4 matrix keypad scan state machine and debounce.
- EC11 quadrature decoding and push-button debounce.
- A common event interface so UI logic is independent of GPIO details.
