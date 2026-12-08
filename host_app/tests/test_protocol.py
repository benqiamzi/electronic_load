import unittest
from unittest.mock import patch

from PySide6.QtCore import QObject, QCoreApplication, Signal

from electronic_load_gui.device import ElectronicLoadDevice
from electronic_load_gui.protocol import ProtocolClient


class FakeTransport(QObject):
    line_received = Signal(str)
    closed = Signal()
    opened = Signal(str)
    error_occurred = Signal(str)
    traffic = Signal(str, str)

    def __init__(self) -> None:
        super().__init__()
        self.writes: list[str] = []
        self.accept_writes = True
        self.is_open = True

    def write_line(self, command: str) -> bool:
        self.writes.append(command)
        return self.accept_writes

    def close(self) -> None:
        self.is_open = False
        self.closed.emit()


class ProtocolClientTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.app = QCoreApplication.instance() or QCoreApplication([])

    def setUp(self) -> None:
        self.transport = FakeTransport()
        self.client = ProtocolClient(self.transport)

    def test_queries_are_strictly_serialized(self) -> None:
        responses: list[tuple[str, str]] = []
        self.client.query("FIRST?", lambda line: responses.append(("first", line)))
        self.client.query("SECOND?", lambda line: responses.append(("second", line)))
        self.assertEqual(self.transport.writes, ["FIRST?"])

        self.transport.line_received.emit("1")
        self.assertEqual(self.transport.writes, ["FIRST?", "SECOND?"])
        self.transport.line_received.emit("2")
        self.assertEqual(responses, [("first", "1"), ("second", "2")])
        self.assertTrue(self.client.is_idle)

    def test_duplicate_poll_key_is_suppressed(self) -> None:
        accepted_first = self.client.query("MEAS:ALL?", lambda line: None, key="measure")
        accepted_second = self.client.query("MEAS:ALL?", lambda line: None, key="measure")
        self.assertTrue(accepted_first)
        self.assertFalse(accepted_second)
        self.assertEqual(self.transport.writes, ["MEAS:ALL?"])

    def test_fire_and_forget_command_precedes_following_query(self) -> None:
        response: list[str] = []
        self.client.command("INP OFF")
        self.client.query("SYST:ERR?", response.append)
        QCoreApplication.processEvents()
        self.assertEqual(self.transport.writes, ["INP OFF", "SYST:ERR?"])
        self.transport.line_received.emit('0,"No error"')
        self.assertEqual(response, ['0,"No error"'])

    def test_automation_drops_outstanding_readbacks_after_poll_timeout(self) -> None:
        with patch("electronic_load_gui.device.SerialTransport", return_value=self.transport):
            device = ElectronicLoadDevice()
        device._ready = True
        device.set_automation_guard(True)
        replies = []
        device.protocol.query("MEAS:ALL?", replies.append)
        device.protocol.query("INP?", replies.append)
        device.protocol._on_timeout()
        self.transport.line_received.emit("4.9837,0.0000,0.0000,-101.91,-101.91")
        self.assertEqual(self.transport.writes, ["MEAS:ALL?"])
        self.assertEqual(replies, [])
        self.assertFalse(device.is_connected)

    def test_disconnect_turns_input_off_and_verifies_before_closing(self) -> None:
        with patch("electronic_load_gui.device.SerialTransport", return_value=self.transport):
            device = ElectronicLoadDevice()
        device._ready = True
        device.protocol.query("STAT?", lambda _: None)
        device.set_input(True)
        finished = []
        device.disconnect_finished.connect(finished.append)

        device.disconnect_device()
        device.disconnect_device()
        device.reset_device()
        self.transport.line_received.emit("ENABLED,NONE,0.1000")
        QCoreApplication.processEvents()
        self.assertEqual(self.transport.writes, ["STAT?", "INP OFF", "SYST:ERR?"])
        self.transport.line_received.emit('0,"No error"')
        self.assertEqual(self.transport.writes[-1], "INP?")
        self.assertTrue(self.transport.is_open)
        self.transport.line_received.emit("0")
        self.assertFalse(self.transport.is_open)
        self.assertEqual(finished, [True])

    def test_disconnect_refuses_on_readback_and_allows_retry(self) -> None:
        with patch("electronic_load_gui.device.SerialTransport", return_value=self.transport):
            device = ElectronicLoadDevice()
        device._ready = True
        finished = []
        device.disconnect_finished.connect(finished.append)

        device.disconnect_device()
        self.transport.line_received.emit('0,"No error"')
        self.transport.line_received.emit("1")
        self.assertEqual(finished, [False])
        self.assertTrue(device.is_connected)
        device.disconnect_device()
        self.transport.line_received.emit('0,"No error"')
        self.transport.line_received.emit("0")
        self.assertEqual(finished, [False, True])

    def test_disconnect_rejects_untrusted_readback_after_timeout(self) -> None:
        with patch("electronic_load_gui.device.SerialTransport", return_value=self.transport):
            device = ElectronicLoadDevice()
        device._ready = True
        finished = []
        device.disconnect_finished.connect(finished.append)
        device.protocol.query("MEAS:ALL?", lambda _: None)
        device.disconnect_device()
        device.protocol._on_timeout()
        QCoreApplication.processEvents()
        self.assertIn("INP OFF", self.transport.writes)
        self.transport.line_received.emit('0,"No error"')
        self.transport.line_received.emit("0")
        self.assertEqual(finished, [False])
        self.assertTrue(device.is_connected)

    def test_usb_loss_during_disconnect_leaves_input_state_unconfirmed(self) -> None:
        with patch("electronic_load_gui.device.SerialTransport", return_value=self.transport):
            device = ElectronicLoadDevice()
        device._ready = True
        finished, errors = [], []
        device.disconnect_finished.connect(finished.append)
        device.error_occurred.connect(errors.append)
        device.disconnect_device()
        self.transport.close()
        self.assertEqual(finished, [False])
        self.assertIn("输入关闭状态未确认", errors[-1])

    def test_dac_voltage_capability_requires_firmware_0_2(self) -> None:
        self.assertFalse(
            ElectronicLoadDevice._supports_dac_voltage("ElectronicLoad,EL-F411,0,0.1.0")
        )
        self.assertTrue(
            ElectronicLoadDevice._supports_dac_voltage("ElectronicLoad,EL-F411,0,0.2.0")
        )

    def test_advanced_control_capability_requires_firmware_0_3(self) -> None:
        self.assertFalse(
            ElectronicLoadDevice._supports_advanced_controls(
                "ElectronicLoad,EL-F411,0,0.2.0"
            )
        )
        self.assertTrue(
            ElectronicLoadDevice._supports_advanced_controls(
                "ElectronicLoad,EL-F411,0,0.3.1"
            )
        )


if __name__ == "__main__":
    unittest.main()
