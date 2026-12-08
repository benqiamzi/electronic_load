#pragma once

#include <cstdint>

#include "stm32f4xx_hal.h"

namespace ElectronicLoad::PHY {

class Beeper {
public:
    explicit Beeper(TIM_HandleTypeDef &timer);

    void init(bool enabled);
    void acknowledge();
    void run(uint32_t nowMs, bool faultActive);

private:
    enum class Phase : uint8_t {
        Idle,
        Confirmation,
        FaultAlarm,
        Gap,
    };

    void startPhase(Phase phase, uint32_t nowMs, uint32_t durationMs);

    static constexpr uint32_t ConfirmationMs = 100;
    static constexpr uint32_t FaultAlarmMs = 5000;
    static constexpr uint32_t GapMs = 60;
    static constexpr uint8_t MaxPendingConfirmations = 4;

    TIM_HandleTypeDef &_timer;
    Phase _phase = Phase::Idle;
    uint32_t _phaseStartedMs = 0;
    uint32_t _phaseDurationMs = 0;
    uint8_t _pendingConfirmations = 0;
    bool _ready = false;
    bool _faultWasActive = false;
};

} // namespace ElectronicLoad::PHY
