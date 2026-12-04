#include "beeper.hpp"

namespace ElectronicLoad::PHY {

Beeper::Beeper(TIM_HandleTypeDef &timer) : _timer(timer) {
}

void Beeper::init(bool enabled) {
    if (enabled) {
        __HAL_TIM_SET_COMPARE(&_timer, TIM_CHANNEL_2, 0);
        _ready = HAL_TIM_PWM_Start(&_timer, TIM_CHANNEL_2) == HAL_OK;
    }
}

void Beeper::acknowledge() {
    if (_ready && _pendingConfirmations < MaxPendingConfirmations) {
        ++_pendingConfirmations;
    }
}

void Beeper::run(uint32_t nowMs, bool faultActive) {
    if (!_ready) {
        return;
    }

    const bool newFault = faultActive && !_faultWasActive;
    _faultWasActive = faultActive;
    if (newFault) {
        _pendingConfirmations = 0;
        startPhase(Phase::FaultAlarm, nowMs, FaultAlarmMs);
        return;
    }

    if (_phase != Phase::Idle && nowMs - _phaseStartedMs < _phaseDurationMs) {
        return;
    }
    if (_phase == Phase::FaultAlarm || _phase == Phase::Confirmation) {
        startPhase(Phase::Gap, nowMs, GapMs);
        return;
    }

    _phase = Phase::Idle;
    if (_pendingConfirmations != 0U) {
        --_pendingConfirmations;
        startPhase(Phase::Confirmation, nowMs, ConfirmationMs);
    }
}

void Beeper::startPhase(Phase phase, uint32_t nowMs, uint32_t durationMs) {
    _phase = phase;
    _phaseStartedMs = nowMs;
    _phaseDurationMs = durationMs;
    const uint32_t compare = phase == Phase::Gap ? 0U
        : (__HAL_TIM_GET_AUTORELOAD(&_timer) + 1U) / 2U;
    __HAL_TIM_SET_COMPARE(&_timer, TIM_CHANNEL_2, compare);
}

} // namespace ElectronicLoad::PHY
