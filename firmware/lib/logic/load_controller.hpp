/**
 * @file load_controller.hpp
 * @brief Constant-current load policy, ramping, limits, and latched faults.
 */

#pragma once

#include <cstdint>

#include "load_math.hpp"
#include "load_types.hpp"
#include "lib/phy/load_output.hpp"

namespace ElectronicLoad::Logic {

class LoadController {
public:
    explicit LoadController(PHY::LoadOutput &output);

    void init(bool hardwareReady, uint32_t nowMs);
    void run(uint32_t nowMs);
    void measurements(const Measurements &measurements);
    void notifyOverCurrentFromIsr();
    void notifyUsbShutdownFromIsr();
    /** Clears the pending shutdown after retiring the USB session, with interrupts masked. */
    void acknowledgeUsbShutdown();

    /**
     * @brief Reports a fast-current limit event from the ADC watchdog ISR.
     *
     * The ISR has disconnected the drivers and reset both feedback loops.
     */
    void notifyCurrentLimitFromIsr();
    float currentLimitA() const;
    uint32_t currentLimitEvents() const;
    uint32_t currentLimitOffTimeUs() const;

    ControlResult current(float amps);
    float current() const;
    ControlResult channelMode(LoadChannelMode mode);
    LoadChannelMode channelMode() const;
    ControlResult fanDuty(float dutyPercent);
    ControlResult automaticFanDuty();
    float fanDuty() const;
    ControlResult input(bool enabled, uint32_t nowMs);
    bool input() const;
    /** Starts an automation output interval that expires unless explicitly renewed. */
    ControlResult startWatchedInput(uint32_t nowMs);
    bool renewInputWatchdog(uint32_t nowMs);
    uint32_t inputWatchdogTrips() const;
    static constexpr uint32_t InputWatchdogMs = 1500;
    ControlResult clearFault(uint32_t nowMs);
    ControlResult setProtectionThresholds(const ProtectionThresholds &thresholds);
    const ProtectionThresholds &protectionThresholds() const;
    bool temperatureProtectionEnabled() const;
    void reset(uint32_t nowMs);

    /**
     * @brief Write a diagnostic DAC setpoint while keeping the load switch disabled.
     * @param amps Equivalent total-current setpoint used for DAC conversion.
     * @return Success when the setpoint was accepted and transmitted to the DAC.
     */
    ControlResult diagnosticDac(float amps);
    ControlResult diagnosticDacZero();
    ControlResult diagnosticDacVoltage(uint8_t channel, float volts);
    float dacVoltage(uint8_t channel) const;
    bool dacManualMode() const;

    LoadState state() const;
    LoadFault fault() const;
    const Measurements &measurements() const;
    OverCurrentSource overCurrentSource() const;
    float overCurrentIna226A() const;
    float overCurrentFastA() const;

private:
    bool measurementFresh(uint32_t nowMs) const;
    bool conditionsSafeForEnable(float requestedCurrent, uint32_t nowMs) const;
    bool fanNeedsFullSpeed() const;
    bool applyFanDuty();
    void trip(LoadFault fault);
    void latchOverCurrent(OverCurrentSource source);
    bool disable(uint32_t nowMs);

    static constexpr float MaximumSingleChannelCurrentA = 2.5f;
    static constexpr float MaximumDualChannelCurrentA = 6.0f;
    static constexpr bool DualChannelCurrentCorrectionEnabled = true;
    // INA240 fast-current monitoring is populated and participates in safety.
    static constexpr bool FastCurrentProtectionEnabled = true;
    // Temporary board configuration: the temperature mux and thermistors are
    // not populated. Set this back to true after that hardware is installed.
    static constexpr bool TemperatureProtectionEnabled = false;
    static constexpr float TemperatureRecoveryC = 70.0f;
    static constexpr float RampAmpsPerMillisecond = 0.001f;
    static constexpr uint32_t MeasurementTimeoutMs = 100;
    static constexpr uint32_t FanCooldownMs = 10000;
    static constexpr float MinimumAutomaticFanDutyPercent = 10.0f;
    static constexpr float FullSpeedFanPowerW = 30.0f;

    // Two 1 ms tick boundaries guarantee at least 1 ms off, regardless of
    // tick phase or the presence of a debugger.
    static constexpr uint32_t OutputSettleTimeUs = 1000;
    static constexpr uint32_t OutputSettleTicks = OutputSettleTimeUs / 1000U + 1U;
    static constexpr float MaximumLiveDacVoltageSum =
        MaximumSingleChannelCurrentA * Math::DacVoltsPerChannelAmp;

    PHY::LoadOutput &_output;
    Measurements _measurements;
    ProtectionThresholds _protectionThresholds;
    LoadState _state = LoadState::Disabled;
    LoadFault _fault = LoadFault::None;
    float _requestedCurrentA = 0.0f;
    float _appliedCurrentA = 0.0f;
    float _manualFanDutyPercent = MinimumAutomaticFanDutyPercent;
    float _idleFanDutyPercent = 0.0f;
    float _fanCooldownDutyPercent = 0.0f;
    uint32_t _fanCooldownStartedMs = 0;
    bool _automaticFan = true;
    bool _fanCooldownActive = false;
    bool _dacManualMode = false;
    bool _inputWatchdogActive = false;
    uint32_t _lastInputWatchdogMs = 0;
    uint32_t _inputWatchdogTrips = 0;
    LoadChannelMode _channelMode = LoadChannelMode::A;
    uint32_t _lastControlMs = 0;
    volatile bool _overcurrentPending = false;
    volatile bool _usbShutdownPending = false;
    OverCurrentSource _overCurrentSource = OverCurrentSource::None;
    float _overCurrentIna226A = 0.0f;
    float _overCurrentFastA = 0.0f;
    bool _hardwareReady = false;

    volatile bool _currentLimitPending = false;
    bool _outputWaiting = false;
    uint32_t _outputResetMs = 0;
    uint32_t _limitEventCount = 0;
};

} // namespace ElectronicLoad::Logic
