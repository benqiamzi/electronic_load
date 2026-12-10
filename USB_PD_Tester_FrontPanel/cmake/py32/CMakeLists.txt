set(drivers_dir "${PROJECT_SOURCE_DIR}/Drivers")
if(NOT IS_DIRECTORY "${drivers_dir}/PY32F0xx_HAL_Driver")
    set(drivers_dir "${PROJECT_SOURCE_DIR}/vendor/PY32F0xx_Firmware/Drivers")
endif()

set(hal_dir "${drivers_dir}/PY32F0xx_HAL_Driver")
set(cmsis_dir "${drivers_dir}/CMSIS")
if(NOT EXISTS "${hal_dir}/Src/py32f0xx_hal.c")
    message(FATAL_ERROR "Puya HAL drivers are missing. Restore Drivers or run scripts/bootstrap.ps1 or scripts/bootstrap.sh.")
endif()

target_sources(${PROJECT_NAME} PRIVATE
    "${PROJECT_SOURCE_DIR}/Core/Src/main.c"
    "${PROJECT_SOURCE_DIR}/Core/Src/py32f0xx_hal_msp.c"
    "${PROJECT_SOURCE_DIR}/Core/Src/py32f0xx_it.c"
    "${PROJECT_SOURCE_DIR}/Core/Src/system_clock.c"
    "${PROJECT_SOURCE_DIR}/Core/Src/system_py32f0xx.c"
    "${PROJECT_SOURCE_DIR}/startup_py32f030xx.s"
    "${hal_dir}/Src/py32f0xx_hal.c"
    "${hal_dir}/Src/py32f0xx_hal_cortex.c"
    "${hal_dir}/Src/py32f0xx_hal_dma.c"
    "${hal_dir}/Src/py32f0xx_hal_gpio.c"
    "${hal_dir}/Src/py32f0xx_hal_pwr.c"
    "${hal_dir}/Src/py32f0xx_hal_rcc.c"
    "${hal_dir}/Src/py32f0xx_hal_rcc_ex.c"
    "${hal_dir}/Src/py32f0xx_hal_tim.c"
    "${hal_dir}/Src/py32f0xx_hal_uart.c"
)

target_include_directories(${PROJECT_NAME} PRIVATE
    "${PROJECT_SOURCE_DIR}/Core/Inc"
    "${hal_dir}/Inc"
    "${cmsis_dir}/Include"
    "${cmsis_dir}/Device/PY32F0xx/Include"
)
target_compile_definitions(${PROJECT_NAME} PRIVATE USE_HAL_DRIVER PY32F030x8)

set(cpu_flags -mcpu=cortex-m0plus -mthumb -mfloat-abi=soft)
target_compile_options(${PROJECT_NAME} PRIVATE
    ${cpu_flags}
    -Wall -ffunction-sections -fdata-sections
    "$<$<COMPILE_LANGUAGE:ASM>:SHELL:-x assembler-with-cpp>"
    $<$<CONFIG:Debug>:-Og>
    $<$<CONFIG:Debug>:-g3>
    $<$<CONFIG:Release>:-Os>
)

set(linker_script "${PROJECT_SOURCE_DIR}/PY32F030x8_FLASH.ld")
target_link_options(${PROJECT_NAME} PRIVATE
    ${cpu_flags}
    "-T${linker_script}"
    "-Wl,-Map=${map_file}"
    -Wl,--gc-sections
    -Wl,--print-memory-usage
    --specs=nano.specs
    --specs=nosys.specs
)
target_link_libraries(${PROJECT_NAME} PRIVATE m)
set_property(TARGET ${PROJECT_NAME} APPEND PROPERTY LINK_DEPENDS "${linker_script}")
