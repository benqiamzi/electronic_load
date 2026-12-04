#include "load_output.hpp"

#include <cmath>

#include "lib/logic/load_math.hpp"
#include "main.h"

namespace ElectronicLoad::PHY {

LoadOutput::LoadOutput(Dac8552 &dac, TIM_HandleTypeDef &referenceTimer,
    TIM_HandleTypeDef &fanTimer) :
    _dac(dac),
    _referenceTimer(referenceTimer),
    _fanTimer(fanTimer) {
}

bool LoadOutput::init() {
    emergencyDisableFromIsr();
    if (!_dac.init()) {
        return false;
    }

    if (!setFanDuty(StartupFanDutyPercent)) {
        return false;
    }
    if (HAL_TIM_PWM_Start(&_fanTimer, TIM_CHANNEL_3) != HAL_OK) {
        return false;
    }

    // The filtered PWM is the reference for the INA240 hardware comparator.
    constexpr float referenceDuty = Logic::DefaultCurrentProtectionA *
        Logic::Math::FastCurrentVoltsPerAmp / Logic::Math::AdcReferenceVoltage;
    const uint32_t referencePeriod = __HAL_TIM_GET_AUTORELOAD(&_referenceTimer) + 1U;
    const uint32_t referenceCompare = static_cast<uint32_t>(std::lround(
        static_cast<float>(referencePeriod) * referenceDuty));
    __HAL_TIM_SET_COMPARE(&_referenceTimer, TIM_CHANNEL_3, referenceCompare);
    if (HAL_TIM_PWM_Start(&_referenceTimer, TIM_CHANNEL_3) != HAL_OK) {
        return false;
    }
    return true;
}

bool LoadOutput::setCurrent(float currentA, Logic::LoadChannelMode mode) {
    const Logic::Math::ChannelCurrents currents = Logic::Math::splitCurrent(currentA, mode);
    const uint16_t channelACode = Logic::Math::currentToDacCode(currents.channelA);
    const uint16_t channelBCode = Logic::Math::currentToDacCode(currents.channelB);
    return _dac.writeBoth(channelACode, channelBCode);
}

bool LoadOutput::setDacVoltage(uint8_t channel, float voltage) {
    const uint16_t code = Logic::Math::dacVoltageToCode(voltage);
    if (channel == 1U) {
        return _dac.writeBoth(code, _dac.channelBCode());
    }
    if (channel == 2U) {
        return _dac.writeBoth(_dac.channelACode(), code);
    }
    return false;
}

float LoadOutput::dacVoltage(uint8_t channel) const {
    if (channel == 1U) {
        return Logic::Math::dacCodeToVoltage(_dac.channelACode());
    }
    if (channel == 2U) {
        return Logic::Math::dacCodeToVoltage(_dac.channelBCode());
    }
    return 0.0f;
}

bool LoadOutput::setFanDuty(float dutyPercent) {
    if (!std::isfinite(dutyPercent) || dutyPercent < 0.0f || dutyPercent > 100.0f) {
        return false;
    }
    const uint32_t period = __HAL_TIM_GET_AUTORELOAD(&_fanTimer) + 1U;
    const uint32_t compare = static_cast<uint32_t>(std::lround(
        static_cast<float>(period) * dutyPercent / 100.0f));
    __HAL_TIM_SET_COMPARE(&_fanTimer, TIM_CHANNEL_3, compare);
    _fanDutyPercent = dutyPercent;
    return true;
}

float LoadOutput::fanDuty() const {
    return _fanDutyPercent;
}

void LoadOutput::connect(Logic::LoadChannelMode mode) {
    const bool useA = mode != Logic::LoadChannelMode::B;
    const bool useB = mode != Logic::LoadChannelMode::A;

    // Connect the selected drivers with their feedback capacitors still reset.
    HAL_GPIO_WritePin(SW_CHA_GPIO_Port, SW_CHA_Pin, useA ? GPIO_PIN_SET : GPIO_PIN_RESET);
    HAL_GPIO_WritePin(SW_CHB_GPIO_Port, SW_CHB_Pin, useB ? GPIO_PIN_SET : GPIO_PIN_RESET);
    HAL_GPIO_WritePin(RES_CHA_GPIO_Port, RES_CHA_Pin, useA ? GPIO_PIN_SET : GPIO_PIN_RESET);
    HAL_GPIO_WritePin(RES_CHB_GPIO_Port, RES_CHB_Pin, useB ? GPIO_PIN_SET : GPIO_PIN_RESET);
    HAL_GPIO_WritePin(TC_EN_GPIO_Port, TC_EN_Pin, GPIO_PIN_SET);
}

bool LoadOutput::makeSafe() {
    emergencyDisableFromIsr();
    return _dac.writeZero();
}

void LoadOutput::emergencyDisableFromIsr() {
    HAL_GPIO_WritePin(TC_EN_GPIO_Port, TC_EN_Pin, GPIO_PIN_RESET);
    HAL_GPIO_WritePin(SW_CHA_GPIO_Port, SW_CHA_Pin, GPIO_PIN_RESET);
    HAL_GPIO_WritePin(SW_CHB_GPIO_Port, SW_CHB_Pin, GPIO_PIN_RESET);
    // COS3157 connects COM to NC at IN=0, closing the reset path across C9.
    HAL_GPIO_WritePin(RES_CHA_GPIO_Port, RES_CHA_Pin, GPIO_PIN_RESET);
    HAL_GPIO_WritePin(RES_CHB_GPIO_Port, RES_CHB_Pin, GPIO_PIN_RESET);
}

} // namespace ElectronicLoad::PHY
