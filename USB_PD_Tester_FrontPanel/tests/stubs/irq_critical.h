#ifndef IRQ_CRITICAL_H
#define IRQ_CRITICAL_H

#include <stdint.h>

// The host test calls the ISR notifications between foreground calls.
static inline uint32_t IRQ_Save(void) { return 0U; }
static inline void IRQ_Restore(uint32_t mask) { (void)mask; }

#endif
