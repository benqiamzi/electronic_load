cmake_minimum_required(VERSION 3.22)

project(USB_PD_Tester_FrontPanel LANGUAGES C ASM)

set(CMAKE_C_STANDARD 11)
set(CMAKE_C_STANDARD_REQUIRED ON)
set(CMAKE_C_EXTENSIONS OFF)
set(CMAKE_EXPORT_COMPILE_COMMANDS ON)

if(NOT CMAKE_BUILD_TYPE AND NOT CMAKE_CONFIGURATION_TYPES)
    set(CMAKE_BUILD_TYPE Debug CACHE STRING "Build type" FORCE)
endif()

add_executable(${PROJECT_NAME})
set_target_properties(${PROJECT_NAME} PROPERTIES SUFFIX ".elf")

target_sources(${PROJECT_NAME} PRIVATE
    lib/app/app.c
    lib/app/hmi.c
    lib/logic/keypad.c
    lib/phy/bsp_board.c
    lib/phy/bsp_keypad.c
    lib/phy/bsp_uart.c
    lib/phy/bsp_uart2.c
)
include(cmake/pins.cmake)
target_include_directories(${PROJECT_NAME} PRIVATE
    "${CMAKE_CURRENT_SOURCE_DIR}"
    "${board_pins_include_dir}"
)

set(hex_image "${CMAKE_CURRENT_BINARY_DIR}/${PROJECT_NAME}.hex")
set(bin_image "${CMAKE_CURRENT_BINARY_DIR}/${PROJECT_NAME}.bin")
set(map_file "${CMAKE_CURRENT_BINARY_DIR}/${PROJECT_NAME}.map")

add_subdirectory(cmake/py32)
include(cmake/p2.cmake)

add_custom_command(TARGET ${PROJECT_NAME} POST_BUILD
    BYPRODUCTS "${hex_image}" "${bin_image}" "${map_file}"
    COMMAND "${CMAKE_OBJCOPY}" -O ihex "$<TARGET_FILE:${PROJECT_NAME}>" "${hex_image}"
    COMMAND "${CMAKE_OBJCOPY}" -O binary "$<TARGET_FILE:${PROJECT_NAME}>" "${bin_image}"
    COMMAND "${CMAKE_SIZE}" "$<TARGET_FILE:${PROJECT_NAME}>"
    COMMENT "Generating Intel HEX and raw binary firmware images"
    VERBATIM
)
