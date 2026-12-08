import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QObject, Signal
from PySide6.QtWidgets import QApplication, QMessageBox, QTextBrowser, QToolBar, QToolButton

from electronic_load_gui import APP_NAME, __version__
from electronic_load_gui.domain import DeviceStatus
from electronic_load_gui.main_window import MainWindow
from electronic_load_gui.serial_transport import PortDescriptor
from electronic_load_gui.theme import PLACEHOLDER


class FakeSerialTransport(QObject):
    opened = Signal(str)
    closed = Signal()
    line_received = Signal(str)
    error_occurred = Signal(str)
    traffic = Signal(str, str)

    def __init__(self, parent: QObject) -> None:
        super().__init__(parent)
        self.is_open = False
        self.port_name = ""
        self.writes: list[str] = []

    @staticmethod
    def available_ports() -> list[PortDescriptor]:
        return [PortDescriptor("COM7", "Electronic Load CDC", "", "", 0x0483, 0x5740)]

    def open(self, name: str) -> None:
        self.is_open = True
        self.port_name = name
        self.opened.emit(name)

    def close(self) -> None:
        if self.is_open:
            self.is_open = False
            self.closed.emit()

    def write_line(self, command: str) -> bool:
        self.writes.append(command)
        self.traffic.emit("TX", command)
        return True


class MainWindowTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self) -> None:
        self.enterContext(
            patch("electronic_load_gui.device.SerialTransport", FakeSerialTransport)
        )
        self.window = MainWindow()
        self.addCleanup(self.window.close)
        self.addCleanup(self.window.device.transport.close)

    def test_channel_poll_does_not_override_pending_selection(self) -> None:
        window = self.window
        window._on_channel_mode("A")
        window.channel_mode_combo.setCurrentIndex(
            window.channel_mode_combo.findData("B")
        )

        window._on_channel_mode("A")

        self.assertEqual(window.channel_mode_combo.currentData(), "B")
        self.assertIn("当前 A", window.apply_channel_mode_button.text())

    def test_settings_opens_help_and_shows_running_version(self) -> None:
        window = self.window
        settings = next(button.menu() for button in window.findChildren(QToolButton) if button.text() == "设置")
        actions = {action.text(): action for action in settings.actions()}
        actions["使用帮助…"].trigger()
        self.addCleanup(window.help_dialog.close)
        guide = window.help_dialog.findChild(QTextBrowser).toPlainText()
        self.assertIn("电子负载", guide)
        self.assertIn("打开 USB PD 离线示例", guide)
        with patch.object(QMessageBox, "about") as about:
            actions["关于…"].trigger()
            self.assertIn(APP_NAME, about.call_args.args[2])
            self.assertIn(__version__, about.call_args.args[2])

    def test_save_communication_log_writes_current_text_as_utf8(self) -> None:
        window = self.window
        self.assertFalse(window.save_log_button.isEnabled())
        self.window.device.traffic.emit("RX", "设备状态：正常")
        self.assertTrue(window.save_log_button.isEnabled())
        with TemporaryDirectory(dir=Path.cwd()) as directory:
            target = Path(directory) / "通信日志.txt"
            with patch("electronic_load_gui.main_window.QFileDialog.getSaveFileName",
                       return_value=(str(target), "")):
                window.save_log_button.click()
            self.assertEqual(target.read_text(encoding="utf-8"), window.log_view.toPlainText() + "\n")
        window.log_view.clear()
        self.assertFalse(window.save_log_button.isEnabled())

    def test_input_on_waits_for_selected_channel_to_be_applied(self) -> None:
        window = self.window
        window._advanced_supported = True
        window.input_button.setEnabled(True)
        window._on_channel_mode("A")
        window.channel_mode_combo.setCurrentIndex(window.channel_mode_combo.findData("B"))

        with patch.object(window.device, "set_input") as set_input, patch(
            "electronic_load_gui.main_window.QMessageBox.warning"
        ) as warning:
            window.input_button.click()
            set_input.assert_not_called()
            self.assertFalse(window.input_button.isChecked())
            warning.assert_called_once()

            window._on_channel_mode("B")
            window.input_button.click()
            set_input.assert_called_once_with(True)

    def test_current_buttons_cycle_steps_and_keep_edits_until_applied(self) -> None:
        window = self.window
        window._set_controls_enabled(True)
        self.assertEqual(window.current_step_left_button.text(), "<")
        self.assertEqual(window.current_step_right_button.text(), ">")
        initial = DeviceStatus("DISABLED", "NONE", 0.300)
        window.device.status_updated.emit(initial)

        with patch.object(window.device, "set_current") as set_current:
            for step, expected in (
                ("10 mA", 0.310), ("100 mA", 0.410), ("1 A", 1.410), ("1 mA", 1.411)
            ):
                self.assertEqual(window.current_step_value.text(), step)
                window.current_up_button.click()
                self.assertEqual(window.current_setpoint.value(), expected)
                window.device.status_updated.emit(initial)
                self.assertEqual(window.current_setpoint.value(), expected)
                window.current_step_left_button.click()

            for step, amps in (("1 mA", 0.001), ("1 A", 1.0), ("100 mA", 0.1), ("10 mA", 0.01)):
                window.current_step_right_button.click()
                self.assertEqual(window.current_step_value.text(), step)
                self.assertEqual(window.current_setpoint.singleStep(), amps)
                self.assertEqual(window.current_setpoint.value(), 1.411)

            window.current_down_button.click()
            self.assertEqual(window.current_setpoint.value(), 1.401)
            set_current.assert_not_called()
            window.apply_current_button.click()
            set_current.assert_called_once_with(1.401)
            window.device.status_updated.emit(initial)
            self.assertEqual(window.current_setpoint.value(), 1.401)
            window.device.status_updated.emit(DeviceStatus("DISABLED", "NONE", 1.401))
            window.device.status_updated.emit(initial)
            self.assertEqual(window.current_setpoint.value(), 0.300)

        window.current_setpoint.setValue(2.499)
        window.current_up_button.click()
        self.assertEqual(window.current_setpoint.value(), 2.500)
        window.current_setpoint.setValue(0.001)
        window.current_down_button.click()
        self.assertEqual(window.current_setpoint.value(), 0.000)
        window.show()
        self.app.processEvents()
        self.assertGreater(window.current_setpoint.lineEdit().width(), 40)

    def test_fan_and_fault_menus_use_the_load_toolbar(self) -> None:
        window = self.window
        toolbar = window.findChild(QToolBar, "mainToolbar")
        for button in (window.fan_menu_button, window.fault_menu_button):
            self.assertIn(button, [toolbar.widgetForAction(a) for a in window._load_toolbar_actions])
        self.assertFalse(window.clear_fault_action.isEnabled())
        self.assertFalse(window.apply_fan_button.isEnabled())

        transport = window.device.transport
        window.connect_button.click()
        for line in (
            "ElectronicLoad,EL-F411,SERIAL,0.3.7",
            "12.0000,0.0000,0.0000,36.00,37.00",
            "FAULT,OVER_TEMPERATURE,0.0000",
            "0.07456,0.00000",
            "AUTO",
            "A",
            "30.0",
            "0",
            "0.000,1000,0",
        ):
            transport.line_received.emit(line)

        self.assertEqual(window.fan_duty_value.text(), "30.000 %")
        self.assertEqual(window.dac_dialog.channel_1_value.text(), "DAC 1\n0.075 V")
        self.assertEqual(window.fault_menu_button.text(), "有故障")
        self.assertTrue(window.fault_menu_button.menu().isAncestorOf(window.fault_value))
        window.clear_fault_action.trigger()
        self.assertIn("SYST:FAULT:CLEAR", transport.writes)
        transport.line_received.emit('0,"No error"')
        transport.line_received.emit("DISABLED,NONE,0.0000")
        for line in ("0", "0.07456,0.00000", "AUTO", "A", "30.0", "0.000,1000,0"):
            transport.line_received.emit(line)
        self.assertEqual(window.fault_menu_button.text(), "无故障")

        window.fan_duty_spin.setValue(55.0)
        window.apply_fan_button.click()
        self.assertIn("FAN:DUTY 55.0", transport.writes)

    def test_quick_current_limit_events_are_visible_without_a_latched_fault(self) -> None:
        window = self.window
        transport = window.device.transport
        window.connect_button.click()
        for line in (
            "ElectronicLoad,EL-F411,SERIAL,0.3.7",
            "9.9975,0.0000,0.0000,36.00,37.00",
            "DISABLED,NONE,2.5000",
            "0.00000,0.00000",
            "AUTO",
            "BOTH",
            "50.0",
            "0",
        ):
            transport.line_received.emit(line)
        self.assertEqual(transport.writes[-1], "DIAG:LIM?")
        transport.line_received.emit("0.000,1000,5495")
        self.assertEqual(window.fault_menu_button.text(), "限流记录")
        self.assertEqual(window.fault_value.text(), "NONE")
        self.assertIn("上次启用累计 5495 次", window.current_limit_value.text())

        window.device._poll_status()
        for line in ("ENABLED,NONE,2.5000", "1", "0.46875,0.46875", "AUTO", "BOTH", "50.0"):
            transport.line_received.emit(line)
        self.assertEqual(transport.writes[-1], "DIAG:LIM?")
        transport.line_received.emit("2.600,1000,6")
        self.assertIn("2.600 A · 累计 6 次", window.current_limit_value.text())
        self.assertIn("至少关断 1 ms", window.current_limit_value.text())

        window.device.disconnect_device()
        transport.line_received.emit('0,"No error"')
        transport.line_received.emit("0")
        self.assertEqual(window.fault_menu_button.text(), "故障")
        self.assertTrue(window.current_limit_value.isHidden())

    def test_disconnect_button_waits_for_confirmed_input_off(self) -> None:
        window = self.window
        transport = window.device.transport
        transport.is_open = True
        window.device._ready = True
        window._on_connection_changed(True, "已连接 COM7")
        window.connect_button.click()

        self.assertIn("INP OFF", transport.writes)
        self.assertFalse(window.connect_button.isEnabled())
        self.assertTrue(transport.is_open)
        transport.line_received.emit('0,"No error"')
        transport.line_received.emit("0")
        self.assertTrue(window.connect_button.isEnabled())
        self.assertEqual(window.connect_button.text(), "连接")

    def test_exit_waits_for_confirmed_input_off_and_can_be_retried(self) -> None:
        window = self.window
        transport = window.device.transport
        transport.is_open = True
        window.device._ready = True
        window.show()

        self.assertFalse(window.close())
        self.assertIn("INP OFF", transport.writes)
        transport.line_received.emit('0,"No error"')
        transport.line_received.emit("1")
        self.assertTrue(window.isVisible())
        self.assertTrue(window.isEnabled())
        self.assertTrue(transport.is_open)

        self.assertFalse(window.close())
        transport.line_received.emit('0,"No error"')
        transport.line_received.emit("0")
        self.app.processEvents()
        self.assertFalse(transport.is_open)
        self.assertFalse(window.isVisible())

    def test_new_firmware_exposes_6a_only_in_verified_dual_mode_and_110w(self) -> None:
        window = self.window
        transport = window.device.transport
        window.connect_button.click()
        transport.line_received.emit("ElectronicLoad,EL-F411,SERIAL,0.3.8")
        self.assertEqual(window.current_setpoint.maximum(), 2.5)
        self.assertEqual(window.protection_dialog.spins[1].maximum(), 6.5)
        self.assertEqual(window.protection_dialog.spins[2].maximum(), 110.0)

        for line in (
            "12.0000,0.0000,0.0000,36.00,37.00", "DISABLED,NONE,2.5000",
            "0.00000,0.00000", "AUTO", "BOTH", "50.0", "0", "0.000,1000,0",
        ):
            transport.line_received.emit(line)
        self.assertEqual(window.current_setpoint.maximum(), 6.0)
        window.protection_action.trigger()
        self.addCleanup(window.protection_dialog.close)
        self.assertEqual(transport.writes[-1], "SYST:PROT?")
        transport.line_received.emit("36.0000,6.5000,110.0000,80.0000,0")
        self.assertEqual(window.protection_dialog.spins[2].value(), 110.0)

        window.current_setpoint.setValue(6.0)
        window.apply_current_button.click()
        self.assertIn("SOUR:CURR 6.0000", transport.writes)
        window.device._accept_channel_mode("A")
        self.assertEqual(window.current_setpoint.maximum(), 2.5)
        self.assertEqual(window.current_setpoint.value(), 2.5)

    def test_live_dac_controls_require_new_firmware_capability(self) -> None:
        window = self.window
        window.device.transport.is_open = True
        window.device._ready = True
        window._on_dac_capability_changed(True)
        window._on_input_state(True)
        self.assertFalse(window.set_dac_2_action.isEnabled())

        window._on_live_dac_capability_changed(True)
        self.assertTrue(window.set_dac_2_action.isEnabled())
        self.assertTrue(window.dac_dialog.apply_button.isEnabled())
        self.assertEqual(window.dac_dialog.voltage_spin.maximum(), 0.5)

        window.dac_dialog.set_mode("MANUAL")
        self.assertIn("MANUAL", window.dac_dialog.context_label.text())

    def test_device_menu_keeps_identification_error_after_serial_closes(self) -> None:
        window = self.window
        transport = window.device.transport
        menu = window.device_menu_button.menu()
        self.assertTrue(menu.isAncestorOf(window.connection_label))
        self.assertEqual(window.connection_label.text(), "未连接")

        window.connect_button.click()
        self.assertEqual(window.connection_label.text(), "正在识别 COM7…")
        transport.line_received.emit("OTHER,MODEL,SERIAL,0.3.5")

        self.assertFalse(transport.is_open)
        self.assertEqual(window.connection_label.text(), "连接失败")
        self.assertIn("OTHER,MODEL,SERIAL,0.3.5", window.connection_error_text.toPlainText())
        self.assertIn("设备识别失败", window.log_view.toPlainText())

        window.connect_button.click()
        self.assertEqual(window.connection_label.text(), "正在识别 COM7…")
        self.assertTrue(window.connection_error_text.isHidden())
        self.assertEqual(transport.writes, ["*IDN?", "*IDN?"])

    def test_protection_menu_reads_applies_and_restores_device_thresholds(self) -> None:
        window = self.window
        transport = window.device.transport
        window.connect_button.click()
        for line in (
            "ElectronicLoad,EL-F411,SERIAL,0.3.7",
            "12.0000,0.0000,0.0000,36.00,37.00",
            "DISABLED,NONE,0.0000",
            "0.00000,0.00000",
            "AUTO",
            "A",
            "30.0",
            "0",
            "0.000,1000,0",
        ):
            transport.line_received.emit(line)

        window.protection_action.trigger()
        dialog = window.protection_dialog
        self.addCleanup(dialog.close)
        self.assertEqual(transport.writes[-1], "SYST:PROT?")
        self.assertFalse(dialog.apply_button.isEnabled())
        defaults = "30.0000,2.7499,50.0000,80.0000,0"
        transport.line_received.emit(defaults)
        self.assertTrue(dialog.apply_button.isEnabled())
        self.assertFalse(dialog.spins[-1].isEnabled())
        self.assertAlmostEqual(dialog.spins[1].value(), 2.750)

        window.device.input_state_updated.emit(True)
        self.assertFalse(dialog.apply_button.isEnabled())
        self.assertFalse(dialog.restore_button.isEnabled())
        window.device.input_state_updated.emit(False)

        dialog.spins[0].setValue(24.0)
        dialog.apply_button.click()
        self.assertEqual(transport.writes[-1], "SYST:PROT 24.0000,2.7499,50.0000,80.0000")
        transport.line_received.emit("24.0000,2.7499,50.0000,80.0000,0")
        self.assertEqual(dialog.spins[0].value(), 24.0)
        self.assertTrue(dialog.restore_button.isEnabled())

        with patch.object(QMessageBox, "question", return_value=QMessageBox.StandardButton.Yes):
            dialog.restore_button.click()
        self.assertEqual(transport.writes[-1], "SYST:PROT:DEF")
        transport.line_received.emit("36.0000,5.5000,50.0000,80.0000,0")
        self.assertEqual(dialog.spins[0].value(), 36.0)
        self.assertEqual(dialog.spins[1].value(), 5.5)

        dialog.spins[1].setValue(2.0)
        dialog.apply_button.click()
        transport.line_received.emit("ERROR,Disable load before changing protection thresholds")
        self.assertIn("Disable load", dialog.status_label.text())
        self.assertFalse(dialog.apply_button.isEnabled())
        self.assertTrue(dialog.read_button.isEnabled())

    def test_protection_menu_does_not_send_commands_to_older_firmware(self) -> None:
        window = self.window
        transport = window.device.transport
        window.connect_button.click()
        transport.line_received.emit("ElectronicLoad,EL-F411,SERIAL,0.3.6")
        window.protection_action.trigger()
        self.addCleanup(window.protection_dialog.close)
        self.assertFalse(window.protection_dialog.read_button.isEnabled())
        self.assertIn("0.3.7", window.protection_dialog.status_label.text())
        self.assertNotIn("SYST:PROT?", transport.writes)
        self.assertNotIn("DIAG:LIM?", transport.writes)

    def test_disconnect_clears_live_readings_without_discarding_history(self) -> None:
        window = self.window
        transport = window.device.transport
        identity = "ElectronicLoad,EL-F411,SERIAL,0.3.5"
        window.connect_button.click()
        transport.line_received.emit(identity)
        transport.line_received.emit("12.3456,1.2345,15.2406,36.02,37.14")
        transport.line_received.emit("FAULT,OVER_TEMPERATURE,1.2500")
        transport.line_received.emit("0.00000,0.00000")
        transport.line_received.emit("BOTH")
        transport.line_received.emit("30.0")
        transport.line_received.emit("1")

        self.assertEqual(window.connection_label.text(), "已连接 COM7")
        self.assertEqual(window.identity_text.toPlainText(), identity)
        self.assertEqual(window.voltage_value.text(), "12.346")
        self.assertEqual(window.current_value.text(), "1.223")
        self.assertEqual(window.power_value.text(), "15.241")
        self.assertEqual(window.left_temp_value.text(), "36.020 °C")
        self.assertEqual(window.right_temp_value.text(), "37.140 °C")
        self.assertEqual(window.requested_value.text(), "1.250 A")
        self.assertEqual(window.fault_value.property("tone"), "error")
        self.assertTrue(window.input_button.isChecked())
        self.assertFalse(window.set_dac_1_action.isEnabled())
        self.assertTrue(window.record_action.isEnabled())
        self.assertFalse(any(command.startswith("INP ") for command in transport.writes))

        window.emergency_button.click()
        self.assertIn("INP OFF", transport.writes)
        window.close()
        self.assertTrue(transport.is_open)
        transport.line_received.emit('0,"No error"')
        self.app.processEvents()
        for response in ('0,"No error"', "0", "0"):
            transport.line_received.emit(response)
        self.app.processEvents()

        self.assertFalse(transport.is_open)
        self.assertEqual(window.identity_text.toPlainText(), PLACEHOLDER)
        self.assertEqual(window.voltage_value.text(), PLACEHOLDER)
        self.assertEqual(window.fault_value.text(), PLACEHOLDER)
        self.assertFalse(window.input_button.isEnabled())
        self.assertFalse(window.record_action.isEnabled())
        self.assertEqual(list(window.trends._voltage_curve.getData()[1]), [12.3456])
        self.assertAlmostEqual(window.trends._current_curve.getData()[1][0], 1.2232176)
        self.assertIn("INP OFF", window.log_view.toPlainText())
        self.assertEqual(
            [command for command in transport.writes if command.startswith("INP ")],
            ["INP OFF", "INP OFF"],
        )


if __name__ == "__main__":
    unittest.main()
