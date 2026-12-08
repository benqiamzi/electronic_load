#pragma once

#include <stdint.h>

extern "C" {

inline uint32_t testPrimask = 0;
inline uint32_t __get_PRIMASK() { return testPrimask; }
inline void __disable_irq() { testPrimask = 1; }
inline void __set_PRIMASK(uint32_t value) { testPrimask = value; }

}
