set(P2_BUZZER_MODE "ACTIVE" CACHE STRING "Front panel buzzer mode: DISABLED, PASSIVE, or ACTIVE")
set_property(CACHE P2_BUZZER_MODE PROPERTY STRINGS DISABLED PASSIVE ACTIVE)
set(buzzer_modes DISABLED PASSIVE ACTIVE)
list(FIND buzzer_modes "${P2_BUZZER_MODE}" buzzer_mode)
if(buzzer_mode EQUAL -1)
    message(FATAL_ERROR "P2_BUZZER_MODE must be DISABLED, PASSIVE, or ACTIVE")
endif()

target_compile_definitions(${PROJECT_NAME} PRIVATE P2_BUZZER_MODE=${buzzer_mode})
target_sources(${PROJECT_NAME} PRIVATE lib/phy/buzzer.c)

set(P2_ENCODER_COUNTS_PER_DETENT "4" CACHE STRING "TIM3 counts per detent; 0 reports raw counts only")
set(P2_ENCODER_DIRECTION "-1" CACHE STRING "Encoder direction multiplier: 1 or -1")
set(P2_ENCODER_FILTER "6" CACHE STRING "TIM3 input capture filter code, 0 through 15")
if(NOT P2_ENCODER_COUNTS_PER_DETENT MATCHES "^(0|[1-9][0-9]*)$"
   OR P2_ENCODER_COUNTS_PER_DETENT GREATER 65535)
    message(FATAL_ERROR "P2_ENCODER_COUNTS_PER_DETENT must be 0 through 65535")
endif()
if(NOT P2_ENCODER_DIRECTION MATCHES "^(-1|1)$" OR NOT P2_ENCODER_FILTER MATCHES "^([0-9]|1[0-5])$")
    message(FATAL_ERROR "Invalid P2 encoder direction or filter")
endif()
target_compile_definitions(${PROJECT_NAME} PRIVATE
    P2_ENCODER_COUNTS_PER_DETENT=${P2_ENCODER_COUNTS_PER_DETENT}
    P2_ENCODER_DIRECTION=${P2_ENCODER_DIRECTION}
    P2_ENCODER_FILTER=${P2_ENCODER_FILTER}
)
target_sources(${PROJECT_NAME} PRIVATE lib/phy/encoder.c lib/logic/encoder_logic.c)
target_sources(${PROJECT_NAME} PRIVATE lib/transport/uart1_transport.c)

option(P2_ASCII_BOOT_LOG "Run in ASCII diagnostic mode instead of the binary endpoint" OFF)
target_compile_definitions(${PROJECT_NAME} PRIVATE P2_ASCII_BOOT_LOG=$<BOOL:${P2_ASCII_BOOT_LOG}>)
target_sources(${PROJECT_NAME} PRIVATE lib/proto/protocol.c)
