#include "load_controller.hpp"

#include <algorithm>
#include <cmath>

#include "load_math.hpp"
#include "main.h"

namespace ElectronicLoad::Logic {

const char *loadStateName(LoadState state) {
    switch (state) {
        case LoadState::Disabled: return "DISABLED";
        case LoadState::Ramping: return "RAMPING";
        case LoadState::Enabled: return "ENABLED";
        case LoadState::Fault: return "FAULT";
    }
    return "UNKNOWN";
}

const char *loadFaultName(LoadFault fault) {
    switch (fault) {
        case LoadFault::None: return "NONE";
        case LoadFault::OverCurrent: return "OVER_CURRENT";
        case LoadFault::OverVoltage: return "OVER_VOLTAGE";
        case LoadFault::OverPower: return "OVER_POWER";
        case LoadFault::OverTemperature: return "OVER_TEMPERATURE";
        case LoadFault::SensorFailure: return "SENSOR_FAILURE";
        case LoadFault::MeasurementFailure: return "MEASUREMENT_FAILURE";
        case LoadFault::OutputFailure: return "OUTPUT_FAILURE";
    }
    return "UNKNOWN";
}

const char *loadChannelModeName(LoadChannelMode mode) {
    switch (mode) {
        case LoadChannelMode::A: return "A";
        case LoadChannelMode::B: return "B";
        case LoadChannelMode::Both: return "BOTH";
    }
    return "UNKNOWN";
}

const char *overCurrentSourceName(OverCurrentSource source) {
    switch (source) {
        case OverCurrentSource::None: return "NONE";
        case OverCurrentSource::Ina226Alert: return "INA226_ALERT";
        case OverCurrentSource::Ina226Measurement: return "INA226_MEAS";
        case OverCurrentSource::FastAdc: return "FAST_ADC";
    }
    return "UNKNOWN";
}

LoadController::LoadController(PHY::LoadOutput &output) : _output(output) {
}

void LoadController::init(bool hardwareReady, uint32_t nowMs) {
    _hardwareReady = hardwareReady;
    _lastControlMs = nowMs;
    if (!hardwareReady) {
        _state = LoadState::Fault;
        _fault = LoadFault::SensorFailure;
        (void)applyFanDuty();
    }
}

void LoadController::run(uint32_t nowMs) {
    if (_overcurrentPending ||
        (input() && HAL_GPIO_ReadPin(INA226_INT_GPIO_Port, INA226_INT_Pin) == GPIO_PIN_RESET)) {
        _overcurrentPending = false;
        latchOverCurrent(OverCurrentSource::Ina226Alert);
        trip(LoadFault::OverCurrent);
    }

    if (_currentLimitPending) {
        _currentLimitPending = false;
        if (input()) {
            _outputWaiting = true;
            _outputResetMs = HAL_GetTick();
            ++_limitEventCount;
        }
    }

    if (_usbShutdownPending) {
        return;
    }

    if (_inputWatchdogActive && nowMs - _lastInputWatchdogMs >= InputWatchdogMs) {
        ++_inputWatchdogTrips;
        (void)disable(nowMs);
    }

    if (!input()) {
        if (_fanCooldownActive && nowMs - _fanCooldownStartedMs >= FanCooldownMs) {
            _fanCooldownActive = false;
            (void)applyFanDuty();
        }
        _lastControlMs = nowMs;
        return;
    }

    if (!measurementFresh(nowMs)) {
        trip(LoadFault::MeasurementFailure);
        return;
    }
    const bool fastOvercurrent = FastCurrentProtectionEnabled &&
        _measurements.fastCurrentA > _protectionThresholds.currentA;
    if (_measurements.currentA > _protectionThresholds.currentA) {
        latchOverCurrent(OverCurrentSource::Ina226Measurement);
        trip(LoadFault::OverCurrent);
        return;
    }
    if (fastOvercurrent) {
        latchOverCurrent(OverCurrentSource::FastAdc);
        trip(LoadFault::OverCurrent);
        return;
    }
    if (_measurements.voltageV > _protectionThresholds.voltageV) {
        trip(LoadFault::OverVoltage);
        return;
    }
    if (_measurements.powerW > _protectionThresholds.powerW) {
        trip(LoadFault::OverPower);
        return;
    }
    if constexpr (TemperatureProtectionEnabled) {
        if (_measurements.leftTemperatureC >= _protectionThresholds.temperatureC ||
            _measurements.rightTemperatureC >= _protectionThresholds.temperatureC) {
            trip(LoadFault::OverTemperature);
            return;
        }
    }

    if (_outputWaiting) {
        _lastControlMs = nowMs;
        if (HAL_GetTick() - _outputResetMs < OutputSettleTicks) {
            return;
        }

        // A shutdown ISR must not run between the protection check and the GPIO writes.
        const uint32_t irqMask = __get_PRIMASK();
        __disable_irq();
        if (!_usbShutdownPending && !_overcurrentPending && !_currentLimitPending &&
            HAL_GPIO_ReadPin(INA226_INT_GPIO_Port, INA226_INT_Pin) == GPIO_PIN_SET) {
            _output.connect(_channelMode);
            _outputWaiting = false;
        }
        __set_PRIMASK(irqMask);
        return;
    }

    if (_dacManualMode) {
        _lastControlMs = nowMs;
        _state = LoadState::Enabled;
        return;
    }

    uint32_t elapsedMs = static_cast<uint32_t>(nowMs - _lastControlMs);
    _lastControlMs = nowMs;
    elapsedMs = std::min<uint32_t>(elapsedMs, 100);
    const float maximumStep = static_cast<float>(elapsedMs) * RampAmpsPerMillisecond;

    if (_appliedCurrentA < _requestedCurrentA) {
        _appliedCurrentA = std::min(_requestedCurrentA, _appliedCurrentA + maximumStep);
    } else if (_appliedCurrentA > _requestedCurrentA) {
        _appliedCurrentA = std::max(_requestedCurrentA, _appliedCurrentA - maximumStep);
    }

    // Software average-current loop was replaced by the hardware clamp: the
    // DAC carries the real setpoint again and the analog loop regulates.
    const float dacCurrentA = DualChannelCurrentCorrectionEnabled && _channelMode == LoadChannelMode::Both
        ? Math::correctedDualChannelCurrentA(_appliedCurrentA) : _appliedCurrentA;
    if (!_output.setCurrent(dacCurrentA, _channelMode)) {
        trip(LoadFault::OutputFailure);
        return;
    }

    _state = std::fabs(_appliedCurrentA - _requestedCurrentA) < 0.0005f
        ? LoadState::Enabled : LoadState::Ramping;
}

void LoadController::measurements(const Measurements &newMeasurements) {
    _measurements = newMeasurements;
    (void)applyFanDuty();
}

void LoadController::notifyOverCurrentFromIsr() {
    _overcurrentPending = true;
}

void LoadController::notifyUsbShutdownFromIsr() {
    _usbShutdownPending = true;
}

void LoadController::acknowledgeUsbShutdown() {
    _usbShutdownPending = false;
}

void LoadController::notifyCurrentLimitFromIsr() {
    _currentLimitPending = true;
}

float LoadController::currentLimitA() const {
    return input() ? DefaultCurrentProtectionA : 0.0f;
}

uint32_t LoadController::currentLimitEvents() const {
    return _limitEventCount;
}

uint32_t LoadController::currentLimitOffTimeUs() const {
    return OutputSettleTimeUs;
}

ControlResult LoadController::current(float amps) {
    const bool dualChannel = _channelMode == LoadChannelMode::Both;
    const float maximumCurrent = dualChannel ? MaximumDualChannelCurrentA : MaximumSingleChannelCurrentA;
    if (!std::isfinite(amps) || amps < 0.0f || amps > maximumCurrent) {
        return ControlResult::failure(dualChannel ? "Current must be between 0 and 6 A in BOTH mode"
                                                  : "Current must be between 0 and 2.5 A in single-channel mode");
    }
    if (amps > _protectionThresholds.currentA) {
        return ControlResult::failure("Requested current exceeds protection threshold");
    }
    if (input() && _measurements.valid &&
        amps * _measurements.voltageV > _protectionThresholds.powerW) {
        return ControlResult::failure("Requested operating point exceeds power protection threshold");
    }
    if (_dacManualMode) {
        if (!_output.setCurrent(0.0f, _channelMode)) {
            trip(LoadFault::OutputFailure);
            return ControlResult::failure("Unable to resume automatic DAC control");
        }
        _dacManualMode = false;
        _appliedCurrentA = 0.0f;
    }
    _requestedCurrentA = amps;
    if (input()) {
        _state = LoadState::Ramping;
    }
    return ControlResult::ok();
}

float LoadController::current() const {
    return _requestedCurrentA;
}

ControlResult LoadController::channelMode(LoadChannelMode mode) {
    if (_state != LoadState::Disabled) {
        return ControlResult::failure("Disable load before changing channel mode");
    }
    if (!_output.makeSafe()) {
        trip(LoadFault::OutputFailure);
        return ControlResult::failure("Unable to initialize selected channel mode");
    }
    _appliedCurrentA = 0.0f;
    _dacManualMode = false;
    _channelMode = mode;
    if (mode != LoadChannelMode::Both) {
        _requestedCurrentA = std::min(_requestedCurrentA, MaximumSingleChannelCurrentA);
    }
    return ControlResult::ok();
}

LoadChannelMode LoadController::channelMode() const {
    return _channelMode;
}

ControlResult LoadController::fanDuty(float dutyPercent) {
    if (!std::isfinite(dutyPercent) || dutyPercent < 0.0f || dutyPercent > 100.0f) {
        return ControlResult::failure("Fan duty must be between 0 and 100 percent");
    }
    if (input() && dutyPercent < PHY::LoadOutput::MinimumActiveFanDutyPercent) {
        return ControlResult::failure("Fan duty must be at least 30 percent while load is enabled");
    }
    if (dutyPercent < 100.0f && fanNeedsFullSpeed()) {
        return ControlResult::failure("Fan must run at 100 percent above 30 W or during a fault");
    }
    if (_state == LoadState::Disabled) {
        if (_fanCooldownActive) {
            return ControlResult::failure("Wait for the 10-second fan cooldown to finish");
        }
        _idleFanDutyPercent = dutyPercent;
    }
    _manualFanDutyPercent = dutyPercent;
    _automaticFan = false;
    if (!applyFanDuty()) {
        trip(LoadFault::OutputFailure);
        return ControlResult::failure("Unable to set fan duty");
    }
    return ControlResult::ok();
}

ControlResult LoadController::automaticFanDuty() {
    _automaticFan = true;
    _idleFanDutyPercent = 0.0f;
    if (!applyFanDuty()) {
        trip(LoadFault::OutputFailure);
        return ControlResult::failure("Unable to set automatic fan duty");
    }
    return ControlResult::ok();
}

float LoadController::fanDuty() const {
    return _output.fanDuty();
}

bool LoadController::fanNeedsFullSpeed() const {
    return _state == LoadState::Fault ||
        (input() && _measurements.valid && _measurements.powerW > FullSpeedFanPowerW);
}

bool LoadController::applyFanDuty() {
    float dutyPercent = _manualFanDutyPercent;
    if (fanNeedsFullSpeed()) {
        dutyPercent = 100.0f;
    } else if (_fanCooldownActive) {
        dutyPercent = _fanCooldownDutyPercent;
    } else if (!input()) {
        dutyPercent = _idleFanDutyPercent;
    } else if (_automaticFan) {
        constexpr float minimumDuty = MinimumAutomaticFanDutyPercent;
        const float powerW = _measurements.valid ? _measurements.powerW : 0.0f;
        const float ratio = std::clamp(powerW / FullSpeedFanPowerW, 0.0f, 1.0f);
        dutyPercent = minimumDuty + (100.0f - minimumDuty) * ratio;
    }
    return _output.fanDuty() == dutyPercent || _output.setFanDuty(dutyPercent);
}

ControlResult LoadController::input(bool enabledValue, uint32_t nowMs) {
    if (!enabledValue) {
        return disable(nowMs) ? ControlResult::ok()
                              : ControlResult::failure("Unable to zero DAC outputs");
    }
    if (_state == LoadState::Fault) {
        return ControlResult::failure("A latched fault must be cleared first");
    }
    if (_usbShutdownPending) {
        return ControlResult::failure("USB session is closing");
    }
    if (input()) {
        return ControlResult::ok();
    }
    if (!conditionsSafeForEnable(_requestedCurrentA, nowMs)) {
        return ControlResult::failure("Measurements or operating point are not safe");
    }
    if (!_automaticFan) {
        _manualFanDutyPercent = std::max(
            _manualFanDutyPercent, PHY::LoadOutput::MinimumActiveFanDutyPercent);
    }
    if (!_output.makeSafe()) {
        trip(LoadFault::OutputFailure);
        return ControlResult::failure("Unable to initialize DAC output");
    }
    _appliedCurrentA = 0.0f;
    _dacManualMode = false;
    _overCurrentSource = OverCurrentSource::None;
    _overCurrentIna226A = 0.0f;
    _overCurrentFastA = 0.0f;
    _currentLimitPending = false;
    _limitEventCount = 0;
    _outputResetMs = HAL_GetTick();
    _outputWaiting = true;
    _state = LoadState::Ramping;
    _fanCooldownActive = false;
    _idleFanDutyPercent = 0.0f;
    if (!applyFanDuty()) {
        trip(LoadFault::OutputFailure);
        return ControlResult::failure("Unable to start cooling fan");
    }
    return ControlResult::ok();
}

bool LoadController::input() const {
    return _state == LoadState::Ramping || _state == LoadState::Enabled;
}

ControlResult LoadController::startWatchedInput(uint32_t nowMs) {
    if (input()) {
        return ControlResult::failure("Output must be off before starting watched input");
    }
    const ControlResult result = input(true, nowMs);
    if (result.success) {
        _lastInputWatchdogMs = nowMs;
        _inputWatchdogActive = true;
    }
    return result;
}

bool LoadController::renewInputWatchdog(uint32_t nowMs) {
    if (!_inputWatchdogActive || _usbShutdownPending || nowMs - _lastInputWatchdogMs >= InputWatchdogMs) {
        return false;
    }
    _lastInputWatchdogMs = nowMs;
    return true;
}

uint32_t LoadController::inputWatchdogTrips() const {
    return _inputWatchdogTrips;
}

ControlResult LoadController::clearFault(uint32_t nowMs) {
    if (_state != LoadState::Fault) {
        return ControlResult::ok();
    }
    if (!_hardwareReady) {
        return ControlResult::failure("Hardware initialization failed; restart required");
    }
    const float recoveryTemperature = std::min(
        TemperatureRecoveryC, _protectionThresholds.temperatureC - 5.0f);
    const bool temperatureUnsafe = TemperatureProtectionEnabled &&
        (_measurements.leftTemperatureC >= recoveryTemperature ||
         _measurements.rightTemperatureC >= recoveryTemperature);
    const float offCurrentLimit = std::min(0.2f, _protectionThresholds.currentA);
    const bool fastCurrentUnsafe = FastCurrentProtectionEnabled &&
        _measurements.fastCurrentA > offCurrentLimit;
    if (!measurementFresh(nowMs) || _measurements.currentA > offCurrentLimit ||
        fastCurrentUnsafe || _measurements.voltageV > _protectionThresholds.voltageV ||
        _measurements.powerW > _protectionThresholds.powerW || temperatureUnsafe) {
        return ControlResult::failure("Fault condition is still present");
    }
    _fault = LoadFault::None;
    _state = LoadState::Disabled;
    (void)applyFanDuty();
    return ControlResult::ok();
}

ControlResult LoadController::setProtectionThresholds(const ProtectionThresholds &thresholds) {
    if (input()) {
        return ControlResult::failure("Disable load before changing protection thresholds");
    }
    if (!Math::protectionThresholdsValid(thresholds)) {
        return ControlResult::failure("Protection thresholds out of range");
    }
    if (!TemperatureProtectionEnabled &&
        thresholds.temperatureC != _protectionThresholds.temperatureC) {
        return ControlResult::failure("Temperature protection is unavailable on this board");
    }
    _protectionThresholds = thresholds;
    return ControlResult::ok();
}

const ProtectionThresholds &LoadController::protectionThresholds() const {
    return _protectionThresholds;
}

bool LoadController::temperatureProtectionEnabled() const {
    return TemperatureProtectionEnabled;
}

void LoadController::reset(uint32_t nowMs) {
    const bool dacZeroed = disable(nowMs);
    _requestedCurrentA = 0.0f;
    _channelMode = LoadChannelMode::A;
    if (dacZeroed) {
        (void)clearFault(nowMs);
    }
}

ControlResult LoadController::diagnosticDac(float amps) {
    if (_state != LoadState::Disabled) {
        return ControlResult::failure("DAC diagnostic requires disabled state");
    }
    if (!std::isfinite(amps) || amps < 0.0f || amps > MaximumSingleChannelCurrentA) {
        return ControlResult::failure("DAC diagnostic value must be between 0 and 2.5 A");
    }

    PHY::LoadOutput::emergencyDisableFromIsr();
    if (!_output.setCurrent(amps, _channelMode)) {
        trip(LoadFault::OutputFailure);
        return ControlResult::failure("Unable to write DAC diagnostic value");
    }
    return ControlResult::ok();
}

ControlResult LoadController::diagnosticDacZero() {
    if (_state == LoadState::Fault) {
        return ControlResult::failure("Clear the latched fault before DAC control");
    }
    if (!_output.setCurrent(0.0f, _channelMode)) {
        trip(LoadFault::OutputFailure);
        return ControlResult::failure("Unable to zero DAC outputs");
    }
    if (input()) {
        _dacManualMode = true;
        _requestedCurrentA = 0.0f;
        _appliedCurrentA = 0.0f;
        _state = LoadState::Enabled;
    } else {
        PHY::LoadOutput::emergencyDisableFromIsr();
    }
    return ControlResult::ok();
}

ControlResult LoadController::diagnosticDacVoltage(uint8_t channel, float volts) {
    if (_state == LoadState::Fault) {
        return ControlResult::failure("Clear the latched fault before DAC control");
    }
    if (channel < 1U || channel > 2U) {
        return ControlResult::failure("DAC channel must be 1 or 2");
    }
    if (!std::isfinite(volts) || volts < 0.0f ||
        volts > Math::DacReferenceVoltage) {
        return ControlResult::failure("DAC voltage must be between 0 and 2.5 V");
    }

    const bool live = input();
    if (live) {
        if (_outputWaiting || _currentLimitPending) {
            return ControlResult::failure("Wait for the load output to reconnect");
        }
        if ((_channelMode == LoadChannelMode::A && channel != 1U) ||
            (_channelMode == LoadChannelMode::B && channel != 2U)) {
            return ControlResult::failure("DAC channel does not match selected load mode");
        }
        const float otherVoltage = _dacManualMode
            ? _output.dacVoltage(channel == 1U ? 2U : 1U) : 0.0f;
        if (volts + otherVoltage > MaximumLiveDacVoltageSum + 0.00001f) {
            return ControlResult::failure("Live DAC A+B setpoints exceed the 2.5 A total limit");
        }
        const float estimatedCurrentA =
            (volts + otherVoltage) / Math::DacVoltsPerChannelAmp;
        if (estimatedCurrentA > _protectionThresholds.currentA) {
            return ControlResult::failure("Live DAC setpoint exceeds current protection threshold");
        }
        if (_measurements.valid &&
            estimatedCurrentA * _measurements.voltageV > _protectionThresholds.powerW) {
            return ControlResult::failure("Live DAC setpoint exceeds power protection threshold");
        }
        if (!_dacManualMode && !_output.setCurrent(0.0f, _channelMode)) {
            trip(LoadFault::OutputFailure);
            return ControlResult::failure("Unable to enter manual DAC control");
        }
    } else {
        PHY::LoadOutput::emergencyDisableFromIsr();
    }
    if (!_output.setDacVoltage(channel, volts)) {
        trip(LoadFault::OutputFailure);
        return ControlResult::failure("Unable to write DAC diagnostic voltage");
    }
    if (live) {
        _dacManualMode = true;
        _requestedCurrentA = 0.0f;
        _appliedCurrentA = 0.0f;
        _state = LoadState::Enabled;
    }
    return ControlResult::ok();
}

float LoadController::dacVoltage(uint8_t channel) const {
    return _output.dacVoltage(channel);
}

bool LoadController::dacManualMode() const {
    return _dacManualMode;
}

LoadState LoadController::state() const {
    return _state;
}

LoadFault LoadController::fault() const {
    return _fault;
}

const Measurements &LoadController::measurements() const {
    return _measurements;
}

OverCurrentSource LoadController::overCurrentSource() const {
    return _overCurrentSource;
}

float LoadController::overCurrentIna226A() const {
    return _overCurrentIna226A;
}

float LoadController::overCurrentFastA() const {
    return _overCurrentFastA;
}

bool LoadController::measurementFresh(uint32_t nowMs) const {
    return _measurements.valid &&
        (!TemperatureProtectionEnabled || _measurements.temperatureValid) &&
        static_cast<uint32_t>(nowMs - _measurements.timestampMs) <= MeasurementTimeoutMs;
}

bool LoadController::conditionsSafeForEnable(float requestedCurrent, uint32_t nowMs) const {
    const bool temperatureSafe = !TemperatureProtectionEnabled ||
        (_measurements.leftTemperatureC < _protectionThresholds.temperatureC &&
         _measurements.rightTemperatureC < _protectionThresholds.temperatureC);
    const float offCurrentLimit = std::min(0.2f, _protectionThresholds.currentA);
    const bool fastCurrentSafe = !FastCurrentProtectionEnabled ||
        _measurements.fastCurrentA <= offCurrentLimit;
    return _hardwareReady && !_overcurrentPending && measurementFresh(nowMs) &&
        HAL_GPIO_ReadPin(INA226_INT_GPIO_Port, INA226_INT_Pin) == GPIO_PIN_SET &&
        _measurements.currentA <= offCurrentLimit && fastCurrentSafe &&
        _measurements.voltageV <= _protectionThresholds.voltageV &&
        _measurements.powerW <= _protectionThresholds.powerW &&
        requestedCurrent <= _protectionThresholds.currentA &&
        requestedCurrent * _measurements.voltageV <= _protectionThresholds.powerW &&
        temperatureSafe;
}

void LoadController::trip(LoadFault newFault) {
    (void)_output.makeSafe();
    _inputWatchdogActive = false;
    _dacManualMode = false;
    _appliedCurrentA = 0.0f;
    _outputWaiting = false;
    _currentLimitPending = false;
    _fault = newFault;
    _state = LoadState::Fault;
    (void)applyFanDuty();
}

void LoadController::latchOverCurrent(OverCurrentSource source) {
    _overCurrentSource = source;
    _overCurrentIna226A = _measurements.currentA;
    _overCurrentFastA = _measurements.fastCurrentA;
}

bool LoadController::disable(uint32_t nowMs) {
    const bool dacZeroed = _output.makeSafe();
    _inputWatchdogActive = false;
    if (input() && dacZeroed) {
        _fanCooldownDutyPercent = _output.fanDuty();
        _fanCooldownStartedMs = nowMs;
        _fanCooldownActive = true;
    }
    _dacManualMode = false;
    _appliedCurrentA = 0.0f;
    _outputWaiting = false;
    _currentLimitPending = false;
    if (_state != LoadState::Fault) {
        _state = dacZeroed ? LoadState::Disabled : LoadState::Fault;
        _fault = dacZeroed ? LoadFault::None : LoadFault::OutputFailure;
    }
    (void)applyFanDuty();
    return dacZeroed;
}

} // namespace ElectronicLoad::Logic
