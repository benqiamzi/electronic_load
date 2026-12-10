# USB-PD Tester — Front Panel Firmware (P2)

Firmware for the PY32F030K28U6 front panel of the electronic load. This module has its own Arm GNU GCC / CMake / Ninja build and SWD image. See the [main-controller firmware](../firmware/README.md) for the STM32F411 build and USB CDC commands.

## 1. Target hardware

| Item | Value |
|---|---|
| MCU | PY32F030K28U6 |
| Core | Arm Cortex-M0+ |
| Flash | 64 KiB |
| SRAM | 8 KiB |
| HSE crystal | 12 MHz, PF0/PF1 |
| System clock | HSE direct at 12 MHz |
| Fallback clock | HSI at 8 MHz |
| Debug | SWD, PA13/PA14, NRST PF2 |
| UART1 | PA2 TX / PA3 RX, 115200 8N1 |

The pin map is frozen to `SCH_Schematic3_2026-12-10.pdf`. See [docs/PINMAP.md](docs/PINMAP.md).

## 2. P2 functionality

- TIM16 PWM and foreground timeout for buzzer playback.
- TIM3 quadrature input and EXTI15 button with debounce, click, and long press.
- USART1 circular RX DMA, queued normal TX DMA, counters, and recovery.
- Binary P2 bring-up protocol with CRC, ACK/NACK and encoder events. See [P2 protocol](docs/P2_PROTOCOL.md).
- The middle LED turns on at boot. Each clockwise detent moves the lit LED one position left. Counterclockwise moves it right, and the selection wraps around at both ends.

The fitted 5 V active buzzer uses timed GPIO switching. The firmware boots with the output low. See [P2 resources](docs/P2_RESOURCES.md) for AF, IRQ, and DMA assignments. The command set is a bring-up draft for coordination with the main controller.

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
- `USB_PD_Tester_FrontPanel.elf`
- `USB_PD_Tester_FrontPanel.hex`
- `USB_PD_Tester_FrontPanel.bin`
- `USB_PD_Tester_FrontPanel.map`

## 6. VS Code workflow

Open `USB_PD_Tester_FrontPanel` in VS Code. Run **P2: Build Debug** or **P2: Build Release** to configure and build the selected CMake preset. The programming tasks build and use the `Debug` image. For DAPLink, use **P2: openocd download** with the Puya OpenOCD installation on `PATH`. To program the `Release` image, select its HEX file in your SWD programmer.

## 7. Hardware test

See [P2 test record](docs/P2_TEST_RECORD.md) for software results and the board acceptance checklist.

UART1 is available at CN1:
- Pin 2 = PA2 / UART1_TX
- Pin 3 = PA3 / UART1_RX
- Pin 4 = GND

Use a 3.3 V USB-UART adapter, 115200 8N1, with TX/RX crossed. Do not connect adapter VCC if the board is already powered by the instrument.

## 8. Clock design note

The direct system clock is 12 MHz HSE with an 8 MHz HSI fallback. The PLL stays disabled. This keeps initial clock bring-up simple. The PY32F030 supports a higher maximum system clock, but increasing it is deferred until the first PCB has passed clock, UART and GPIO verification.

## 9. Directory structure

```text
USB_PD_Tester_FrontPanel/
├── .vscode/
├── Core/
│   ├── Inc/                    # HAL configuration and core headers
│   └── Src/                    # Initialization, clock, and interrupts
├── lib/
│   ├── app/                    # P2 commands and encoder-controlled LEDs
│   ├── logic/                  # Encoder detents and button events
│   ├── phy/                    # GPIO, TIM, EXTI and USART1/DMA
│   ├── proto/                  # P2 frame encoding and decoding
│   └── transport/              # RX ring, TX queue and recovery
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

## 10. P2 build settings

- `P2_BUZZER_MODE` is `DISABLED`, `PASSIVE` or `ACTIVE`. The default is `ACTIVE` for the confirmed 5 V active part.
- `P2_ENCODER_COUNTS_PER_DETENT` defaults to 4 based on the fitted encoder. Use 0 for raw-count-only mode. `P2_ENCODER_DIRECTION` defaults to -1 to map decreasing TIM3 counts to clockwise rotation. `P2_ENCODER_FILTER` sets the TIM3 input filter.
- `P2_ASCII_BOOT_LOG` defaults to OFF. ON builds the startup diagnostic mode with binary command processing disabled.

```bash
cmake --preset Debug -B build/p2-passive -DP2_BUZZER_MODE=PASSIVE
cmake --build build/p2-passive
```
