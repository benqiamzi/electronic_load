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
target_include_directories(p2_tests PRIVATE stubs ..)
if(MSVC)
    target_compile_options(p2_tests PRIVATE /W4 /WX /UNDEBUG)
else()
    target_compile_options(p2_tests PRIVATE -Wall -Wextra -Werror -UNDEBUG)
endif()
add_test(NAME p2_tests COMMAND p2_tests)
set_tests_properties(p2_tests PROPERTIES TIMEOUT 10)
