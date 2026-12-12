cmake_minimum_required(VERSION 3.22)
project(FrontPanelP2Tests LANGUAGES C)
set(CMAKE_C_STANDARD 11)
set(CMAKE_C_STANDARD_REQUIRED ON)
set(CMAKE_C_EXTENSIONS OFF)
enable_testing()

add_executable(p2_tests
    test_p2.c
    ../lib/logic/encoder_logic.c
    ../lib/proto/protocol.c
    ../lib/transport/uart1_transport.c
)
add_executable(hmi_tests test_hmi.c ../lib/app/hmi.c)
add_executable(keypad_tests test_keypad.c ../lib/logic/keypad.c)

foreach(test_target IN ITEMS p2_tests hmi_tests keypad_tests)
    target_include_directories(${test_target} PRIVATE stubs ..)
    if(MSVC)
        target_compile_options(${test_target} PRIVATE /W4 /WX /UNDEBUG)
    else()
        target_compile_options(${test_target} PRIVATE -Wall -Wextra -Werror -UNDEBUG)
    endif()
    add_test(NAME ${test_target} COMMAND ${test_target})
    set_tests_properties(${test_target} PROPERTIES TIMEOUT 10)
endforeach()
