"""Exercise a P2 firmware through the front panel UART1 connection."""

import argparse
import binascii
import struct
import time

import serial

SYNC = b"\xaa\x55"
PING, STATUS = 1, 2
ACK, NACK, INPUT, KEYPAD = 0x80, 0x81, 0x90, 0x91


def encode(cmd, data=b""):
    payload = bytes((cmd, len(data))) + data
    return SYNC + payload + struct.pack(">H", binascii.crc_hqx(payload, 0xFFFF))


class Link:
    def __init__(self, port):
        self.port = port
        self.pending = bytearray()

    def extract(self):
        start = self.pending.find(SYNC)
        if start < 0:
            self.pending[:] = self.pending[-1:]
            return None
        del self.pending[:start]
        if len(self.pending) < 4:
            return None
        length = self.pending[3]
        if length > 64:
            raise AssertionError(f"Device sent invalid length {length}")
        total = 6 + length
        if len(self.pending) < total:
            return None
        payload = bytes(self.pending[2:total - 2])
        crc = int.from_bytes(self.pending[total - 2:total], "big")
        del self.pending[:total]
        expected_crc = binascii.crc_hqx(payload, 0xFFFF)
        if expected_crc != crc:
            raise AssertionError(f"Device response CRC mismatch: {payload.hex()}, received {crc:04x}, expected {expected_crc:04x}")
        return payload[0], payload[2:]

    def receive(self, timeout=3.0):
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            frame = self.extract()
            if frame is None:
                self.pending.extend(self.port.read(self.port.in_waiting or 1))
            elif frame[0] not in (INPUT, KEYPAD):
                return frame
        raise TimeoutError("No P2 UART1 response")

    def status(self):
        self.port.write(encode(STATUS))
        cmd, data = self.receive()
        if cmd != ACK or len(data) != 64 or data[:2] != bytes((STATUS, 1)):
            raise AssertionError(f"Invalid STATUS response: {cmd:#x} {data.hex()}")
        if data[2] not in (0, 1):
            raise AssertionError(f"Unexpected P2 clock source {data[2]}")
        keys = (
            "uptime", "raw_position", "detents", "encoder_drops",
            "ore", "framing", "noise", "parity", "dma_errors",
            "rx_overflow", "rx_high_water", "tx_full", "tx_discarded",
            "recoveries", "restart_failures",
        )
        return dict(zip(keys, struct.unpack(">15I", data[4:])))


def check_recovery(link, fault):
    port = link.port
    before = link.status()
    if fault == "break":
        port.send_break(duration=0.03)
    else:
        # A 9600-baud zero stays low past the target's 115200-baud stop sample.
        baud = port.baudrate
        try:
            port.baudrate = 9600
            port.write(b"\x00" * 4)
            port.flush()
            time.sleep(0.03)
        finally:
            port.baudrate = baud
    time.sleep(0.15)
    recovered = link.status()
    fields = ("recoveries", "framing", "ore", "restart_failures")
    changes = {key: recovered[key] - before[key] for key in fields}
    assert changes["recoveries"] > 0, changes
    assert changes["framing"] > 0 or changes["ore"] > 0, changes
    assert changes["restart_failures"] == 0, changes
    message = b"after line fault"
    port.write(encode(PING, message))
    assert link.receive() == (ACK, bytes((PING,)) + message)
    print(f"RX recovered after {fault} injection and replied to PING: {changes}")


def run(port_name, count, window, fault):
    with serial.Serial(port_name, 115200, timeout=0.02, write_timeout=2) as port:
        link = Link(port)
        port.reset_input_buffer()
        port.write(encode(PING, b"P2"))
        assert link.receive() == (ACK, bytes((PING,)) + b"P2")
        before = link.status()
        print(f"Initial STATUS: {before}")
        start = time.monotonic()
        for offset in range(0, count, window):
            burst = [
                struct.pack(">I", n) + bytes((n & 0xFF,)) * 59
                for n in range(offset, min(offset + window, count))
            ]
            port.write(b"".join(encode(PING, data) for data in burst))
            for index, data in enumerate(burst, offset):
                try:
                    response = link.receive()
                except (AssertionError, TimeoutError) as exc:
                    raise AssertionError(f"PING frame {index}: {exc}") from exc
                if response != (ACK, bytes((PING,)) + data):
                    raise AssertionError(f"PING frame {index}: unexpected {response[0]:#04x} {response[1].hex()}")

        elapsed = time.monotonic() - start
        after = link.status()
        errors = ("ore", "framing", "noise", "parity", "dma_errors", "rx_overflow", "tx_full")
        assert all(after[k] == before[k] for k in errors), (before, after)
        print(f"{count} frames, {count * 63} payload bytes echoed, {elapsed:.3f} s, RX high water {after['rx_high_water']} B")

        bad = bytearray(encode(PING, b"crc"))
        bad[-1] ^= 1
        port.write(bad)
        assert link.receive() == (NACK, bytes((PING, 3)))
        port.write(bytes((0xAA, 0x55, PING, 65)))
        assert link.receive() == (NACK, bytes((PING, 2)))
        port.write(encode(0x33))
        assert link.receive() == (NACK, bytes((0x33, 1)))
        port.write(encode(PING, b"timeout")[:5])
        assert link.receive() == (NACK, bytes((PING, 4)))
        print("CRC, length, command and timeout NACKs verified.")

        if fault:
            check_recovery(link, fault)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("port", help="Serial device connected to front-panel UART1")
    parser.add_argument("--frames", type=int, default=256)
    parser.add_argument("--window", type=int, default=4)
    faults = parser.add_mutually_exclusive_group()
    faults.add_argument("--inject-break", dest="fault", action="store_const", const="break",
                        help="assert serial BREAK if the adapter supports it")
    faults.add_argument("--inject-framing", dest="fault", action="store_const", const="framing",
                        help="inject UART framing errors with a temporary baud mismatch")
    args = parser.parse_args()
    if args.frames <= 0 or not 1 <= args.window <= 6:
        parser.error("Use a positive frame count and a transmit window from 1 to 6")
    run(args.port, args.frames, args.window, args.fault)


if __name__ == "__main__":
    main()
