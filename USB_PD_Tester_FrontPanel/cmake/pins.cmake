# Front-panel PCB pin map from SCH_Schematic3_2026-12-10.pdf, sheet 2.
set(board_pin_definitions "")

# Register a signal, GPIO port letter, pin number, and optional HAL alternate function.
function(board_pin signal port pin)
    if(NOT port MATCHES "^[ABF]$" OR NOT pin MATCHES "^([0-9]|1[0-5])$")
        message(FATAL_ERROR "Invalid GPIO for ${signal}: P${port}${pin}")
    endif()

    string(APPEND board_pin_definitions
        "#define ${signal}_GPIO_Port GPIO${port}\n"
        "#define ${signal}_Pin GPIO_PIN_${pin}\n"
    )
    if(ARGC GREATER 3)
        string(APPEND board_pin_definitions
            "#define ${signal}_AF ${ARGV3}\n"
            "#define ${signal}_GPIO_CLK_ENABLE() __HAL_RCC_GPIO${port}_CLK_ENABLE()\n"
        )
    endif()
    set(board_pin_definitions "${board_pin_definitions}" PARENT_SCOPE)
endfunction()

# Active-low status LEDs and active-high buzzer.
board_pin(LED0                 A  1)
board_pin(LED1                 A  0)
board_pin(LED2                 F  3)
board_pin(BUZZER_PWM           B  8 GPIO_AF2_TIM16)

# Main controller and serial display.
board_pin(UART1_TX             A  2 GPIO_AF1_USART1)
board_pin(UART1_RX             A  3 GPIO_AF1_USART1)
board_pin(UART2_TX             A  4 GPIO_AF9_USART2)
board_pin(UART2_RX             A  5 GPIO_AF9_USART2)
set(board_uart1_instance USART1)
set(board_uart2_instance USART2)
set(board_uart1_baudrate 115200U)
set(board_uart2_baudrate 9600U)

# 4 x 4 matrix keypad.
board_pin(KEY_ROW0             A  6)
board_pin(KEY_ROW1             A  7)
board_pin(KEY_ROW2             B  0)
board_pin(KEY_ROW3             B  1)
board_pin(KEY_COL0             A 12)
board_pin(KEY_COL1             A 11)
board_pin(KEY_COL2             A 10)
board_pin(KEY_COL3             A  9)

# EC11 rotary encoder and push switch.
board_pin(ENC_A                B  4 GPIO_AF1_TIM3)
board_pin(ENC_B                B  5 GPIO_AF1_TIM3)
board_pin(ENC_SW               A 15)

# Reserved interfaces. ADC_IN8 and ADC_IN9 are the PCB net names.
board_pin(I2C_SCL              B  6)
board_pin(I2C_SDA              B  7)
board_pin(ADC_IN8              B  3)
board_pin(ADC_IN9              A  8)
board_pin(EXT_INT              B  2)

# Debug, reset, BOOT0, and external crystal.
board_pin(SWDIO                A 13)
board_pin(SWCLK                A 14)
board_pin(ENC_SW_NRESET        F  2)
board_pin(BOOT0                F  4)
board_pin(HSE_OSCIN            F  0)
board_pin(HSE_OSCOUT           F  1)
set(board_hse_value_hz 12000000U)

set(board_pins_include_dir "${CMAKE_CURRENT_BINARY_DIR}/generated")
configure_file(
    "${CMAKE_CURRENT_LIST_DIR}/board_pins.h.in"
    "${board_pins_include_dir}/board_pins.h"
    @ONLY
)
