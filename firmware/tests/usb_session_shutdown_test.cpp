#include <cassert>
#include <string>
#include <string_view>

#include "lib/logic/load_controller.hpp"
#include "lib/transport/usb_cdc_transport.hpp"
#include "usbd_cdc_if.h"

using ElectronicLoad::Transport::UsbCdcTransport;

namespace {

std::string_view inFlight;
unsigned transmitCount = 0;
bool stageConnected = false;

void receive(UsbCdcTransport &transport, std::string_view text) {
    transport.receiveFromIsr(reinterpret_cast<const uint8_t *>(text.data()), text.size());
}

std::string read(UsbCdcTransport &transport) {
    std::string result;
    uint8_t value;
    while (transport.pop(value)) {
        result.push_back(static_cast<char>(value));
    }
    return result;
}

void synchronize(UsbCdcTransport &transport) {
    const uint32_t mask = __get_PRIMASK();
    __disable_irq();
    assert(transport.synchronizeSession());
    __set_PRIMASK(mask);
}

void testDtrCloseDropsOldCommands() {
    UsbCdcTransport transport;
    transport.configureFromIsr(true);
    transport.controlLineFromIsr(true);
    synchronize(transport);
    receive(transport, "INP ON\nINP ");

    assert(transport.controlLineFromIsr(false));
    receive(transport, "ON\n");
    assert(read(transport).empty());
    transport.controlLineFromIsr(true);
    receive(transport, "INP?\n");
    synchronize(transport);
    assert(read(transport) == "INP?\n");
}

void testSuspendAndDeinitializeRetireThePreviousSession() {
    UsbCdcTransport transport;
    transport.configureFromIsr(true);
    synchronize(transport);
    receive(transport, "*IDN?\n");
    assert(read(transport) == "*IDN?\n");

    receive(transport, "INP ON\n");
    transport.suspendFromIsr(true);
    receive(transport, "INP ON\n");
    assert(!transport.send("while suspended"));
    transport.suspendFromIsr(false);
    receive(transport, "STAT?\n");
    synchronize(transport);
    assert(read(transport) == "STAT?\n");

    assert(transport.send("before reset"));
    transport.run();
    assert(inFlight == "before reset");
    transport.configureFromIsr(false);
    receive(transport, "INP ON\n");
    transport.configureFromIsr(true);
    receive(transport, "*IDN?\n");
    synchronize(transport);
    assert(read(transport) == "*IDN?\n");
    assert(transport.send("fresh response"));
    transport.run();
    assert(inFlight == "fresh response");
}

void testDtrCloseRetainsOnlyTheBufferUsedByUsb() {
    UsbCdcTransport transport;
    transport.configureFromIsr(true);
    transport.controlLineFromIsr(true);
    synchronize(transport);
    assert(transport.send("old active"));
    assert(transport.send("old queued"));
    transport.run();
    assert(inFlight == "old active");
    const auto submitted = transmitCount;

    assert(transport.controlLineFromIsr(false));
    transport.controlLineFromIsr(true);
    synchronize(transport);
    assert(transport.send("new"));
    transport.run();
    assert(transmitCount == submitted);
    assert(inFlight == "old active");
    transport.transmitCompleteFromIsr();
    transport.run();
    assert(transmitCount == submitted + 1);
    assert(inFlight == "new");
}

} // namespace

extern "C" uint8_t CDC_Transmit_FS(uint8_t *data, uint16_t length) {
    inFlight = std::string_view(reinterpret_cast<const char *>(data), length);
    ++transmitCount;
    return USBD_OK;
}

namespace ElectronicLoad::PHY {

Dac8552::Dac8552(SPI_HandleTypeDef &spi) : _spi(spi) {}

LoadOutput::LoadOutput(Dac8552 &dac, TIM_HandleTypeDef &referenceTimer, TIM_HandleTypeDef &fanTimer) :
    _dac(dac), _referenceTimer(referenceTimer), _fanTimer(fanTimer) {}

bool LoadOutput::setCurrent(float, Logic::LoadChannelMode) { return true; }
bool LoadOutput::setDacVoltage(uint8_t, float) { return true; }
float LoadOutput::dacVoltage(uint8_t) const { return 0.0f; }
bool LoadOutput::setFanDuty(float duty) { _fanDutyPercent = duty; return true; }
float LoadOutput::fanDuty() const { return _fanDutyPercent; }

void LoadOutput::connect(Logic::LoadChannelMode) {
    assert(__get_PRIMASK() != 0U);
    stageConnected = true;
}

bool LoadOutput::makeSafe() {
    emergencyDisableFromIsr();
    return true;
}

void LoadOutput::emergencyDisableFromIsr() { stageConnected = false; }

} // namespace ElectronicLoad::PHY

namespace {

void testInterruptedRampCannotReconnectOutput() {
    using namespace ElectronicLoad;
    SPI_HandleTypeDef spi;
    TIM_HandleTypeDef timer;
    PHY::Dac8552 dac(spi);
    PHY::LoadOutput output(dac, timer, timer);
    Logic::LoadController controller(output);
    testTick = 0;
    controller.init(true, 0);
    Logic::Measurements measurements;
    measurements.valid = true;
    measurements.voltageV = 5.0f;
    controller.measurements(measurements);
    assert(controller.current(0.1f));
    assert(controller.input(true, 0));
    assert(!stageConnected);

    output.emergencyDisableFromIsr();
    controller.notifyUsbShutdownFromIsr();
    testTick = 2;
    controller.run(2);
    assert(!stageConnected);
    assert(!controller.input(true, 2));

    __disable_irq();
    controller.acknowledgeUsbShutdown();
    __set_PRIMASK(0U);
    assert(controller.input(false, 2));
    assert(controller.state() == Logic::LoadState::Disabled);
    assert(controller.current() == 0.1f);
    testTick = 3;
    controller.run(testTick);
    assert(!stageConnected);

    assert(controller.input(true, 3));
    testTick = 4;
    controller.run(testTick);
    assert(!stageConnected);
    testTick = 5;
    controller.run(testTick);
    assert(stageConnected);

    output.emergencyDisableFromIsr();
    controller.notifyCurrentLimitFromIsr();
    testTick = 6;
    controller.run(testTick);
    testTick = 7;
    controller.run(testTick);
    assert(!stageConnected);
    testTick = 8;
    controller.run(testTick);
    assert(stageConnected);
}

void testWatchedInputRenewalAndExpiry() {
    using namespace ElectronicLoad;
    SPI_HandleTypeDef spi;
    TIM_HandleTypeDef timer;
    PHY::Dac8552 dac(spi);
    PHY::LoadOutput output(dac, timer, timer);
    Logic::LoadController controller(output);
    constexpr uint32_t startMs = UINT32_MAX - 500U;
    controller.init(true, startMs);
    Logic::Measurements measurements;
    measurements.valid = true;
    measurements.voltageV = 5.0f;
    auto runWithFreshSample = [&](uint32_t nowMs) {
        testTick = nowMs;
        measurements.timestampMs = nowMs;
        controller.measurements(measurements);
        controller.run(nowMs);
    };

    runWithFreshSample(startMs);
    assert(controller.current(0.1f));
    assert(controller.startWatchedInput(startMs));
    runWithFreshSample(startMs + 2U);
    assert(stageConnected);
    assert(!controller.startWatchedInput(startMs + 3U));
    assert(controller.renewInputWatchdog(startMs + 350U));

    const uint32_t expiryMs = startMs + 350U + Logic::LoadController::InputWatchdogMs;
    runWithFreshSample(expiryMs - 1U);
    assert(controller.input());
    assert(stageConnected);
    assert(!controller.renewInputWatchdog(expiryMs));
    runWithFreshSample(expiryMs);
    assert(!controller.input());
    assert(!stageConnected);
    assert(controller.inputWatchdogTrips() == 1U);
    assert(!controller.renewInputWatchdog(expiryMs + 1U));

    assert(controller.startWatchedInput(expiryMs));
    assert(controller.input(false, expiryMs));
    runWithFreshSample(expiryMs + Logic::LoadController::InputWatchdogMs);
    assert(!controller.renewInputWatchdog(expiryMs + Logic::LoadController::InputWatchdogMs));
    assert(controller.inputWatchdogTrips() == 1U);
}

} // namespace

int main() {
    testDtrCloseDropsOldCommands();
    testSuspendAndDeinitializeRetireThePreviousSession();
    testDtrCloseRetainsOnlyTheBufferUsedByUsb();
    testInterruptedRampCannotReconnectOutput();
    testWatchedInputRenewalAndExpiry();
}
