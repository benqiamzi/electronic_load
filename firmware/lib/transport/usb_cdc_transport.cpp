#include "usb_cdc_transport.hpp"

#include <algorithm>
#include <cstring>

extern "C" {
#include "stm32f4xx.h"
#include "usbd_cdc_if.h"
}

namespace ElectronicLoad::Transport {

void UsbCdcTransport::configureFromIsr(bool configured) {
    _configured = configured;
    _suspended = false;
    _dtrObserved = false;
    _dtr = false;
    invalidateFromIsr(true);
}

void UsbCdcTransport::suspendFromIsr(bool suspended) {
    _suspended = suspended;
    if (suspended) {
        invalidateFromIsr(false);
    }
}

bool UsbCdcTransport::controlLineFromIsr(bool dtr) {
    const bool closed = _dtr && !dtr;
    _dtr = dtr;
    if (dtr) {
        _dtrObserved = true;
    }
    if (closed) {
        invalidateFromIsr(false);
    }
    return closed;
}

bool UsbCdcTransport::sessionOpen() const {
    return _configured && !_suspended && (!_dtrObserved || _dtr);
}

void UsbCdcTransport::invalidateFromIsr(bool endpointsReset) {
    // Retire old bytes now so packets from a reopened session can be queued.
    _rxHead = _rxTail;
    _rxOverflow = false;
    if (endpointsReset) {
        _endpointsReset = true;
    }
    _sessionInvalidated = true;
}

void UsbCdcTransport::receiveFromIsr(const uint8_t *data, size_t length) {
    if (!sessionOpen()) {
        return;
    }
    for (size_t index = 0; index < length; ++index) {
        const uint16_t next = static_cast<uint16_t>((_rxHead + 1U) % RxSize);
        if (next == _rxTail) {
            _rxOverflow = true;
            return;
        }
        _rx[_rxHead] = data[index];
        _rxHead = next;
    }
}

void UsbCdcTransport::transmitCompleteFromIsr() {
    _txComplete = true;
}

bool UsbCdcTransport::synchronizeSession() {
    if (!_sessionInvalidated) {
        return false;
    }
    if (_endpointsReset || _txComplete) {
        _txActive = false;
    }
    // DTR loss or suspend can leave the USB IN endpoint referencing one buffer.
    // Keep that entry reserved until the peripheral completes or resets it.
    _txCount = _txActive ? 1U : 0U;
    _txHead = static_cast<uint8_t>((_txTail + _txCount) % TxDepth);
    _txComplete = false;
    _endpointsReset = false;
    _sessionInvalidated = false;
    return true;
}

bool UsbCdcTransport::pop(uint8_t &value) {
    const uint32_t irqMask = __get_PRIMASK();
    __disable_irq();
    const bool available = !_sessionInvalidated && sessionOpen() && _rxTail != _rxHead;
    if (available) {
        value = _rx[_rxTail];
        _rxTail = static_cast<uint16_t>((_rxTail + 1U) % RxSize);
    }
    __set_PRIMASK(irqMask);
    return available;
}

bool UsbCdcTransport::send(const char *text) {
    if (text == nullptr || _sessionInvalidated || !sessionOpen() || _txCount >= TxDepth) {
        return false;
    }
    const size_t length = std::min(std::strlen(text), TxSize - 1U);
    TxEntry &entry = _tx[_txHead];
    std::memcpy(entry.data.data(), text, length);
    entry.length = static_cast<uint16_t>(length);
    _txHead = static_cast<uint8_t>((_txHead + 1U) % TxDepth);
    ++_txCount;
    return true;
}

void UsbCdcTransport::run() {
    // The USB reset ISR can release the CDC class between checking it and
    // submitting a packet. Keep this non-blocking handoff in one critical section.
    const uint32_t irqMask = __get_PRIMASK();
    __disable_irq();
    if (_sessionInvalidated || !sessionOpen()) {
        __set_PRIMASK(irqMask);
        return;
    }
    if (_txComplete) {
        _txComplete = false;
        if (_txActive && _txCount > 0) {
            _txTail = static_cast<uint8_t>((_txTail + 1U) % TxDepth);
            --_txCount;
        }
        _txActive = false;
    }

    if (!_txActive && _txCount != 0) {
        TxEntry &entry = _tx[_txTail];
        _txActive = CDC_Transmit_FS(entry.data.data(), entry.length) == USBD_OK;
    }
    __set_PRIMASK(irqMask);
}

bool UsbCdcTransport::consumeRxOverflow() {
    const bool overflow = _rxOverflow;
    _rxOverflow = false;
    return overflow;
}

} // namespace ElectronicLoad::Transport
