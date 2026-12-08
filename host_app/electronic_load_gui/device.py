from __future__ import annotations

from dataclasses import asdict, replace
from datetime import datetime, timezone
import time
from typing import Callable

from PySide6.QtCore import QObject, QTimer, Signal, Slot

from .domain import (
    DUAL_CHANNEL_CURRENT_MAX_A,
    LEGACY_PROTECTION_RANGES,
    PROTECTION_RANGES,
    SINGLE_CHANNEL_CURRENT_MAX_A,
    DeviceStatus,
    ProtectionRanges,
    MeasurementSnapshot,
    ProtectionThresholds,
    ResponseError,
    format_channel_mode_command,
    format_current_command,
    format_dac_voltage_command,
    format_fan_duty_command,
    format_protection_command,
    parse_channel_mode,
    parse_current,
    parse_current_limit,
    parse_device_error,
    parse_dac_voltages,
    parse_identity,
    parse_fan_duty,
    parse_measurements,
    parse_protection_thresholds,
    parse_status,
    parse_switch_state,
)
from .protocol import ProtocolClient
from .serial_transport import PortDescriptor, SerialTransport


class ElectronicLoadDevice(QObject):
    connection_changed = Signal(bool, str)
    identity_changed = Signal(str)
    measurements_updated = Signal(object)
    status_updated = Signal(object)
    input_state_updated = Signal(bool)
    dac_voltages_updated = Signal(object)
    dac_capability_changed = Signal(bool)
    live_dac_capability_changed = Signal(bool)
    dac_mode_updated = Signal(str)
    channel_mode_updated = Signal(str)
    fan_duty_updated = Signal(float)
    advanced_control_capability_changed = Signal(bool)
    protection_thresholds_updated = Signal(object)
    current_limit_updated = Signal(object)
    protection_error = Signal(str)
    error_occurred = Signal(str)
    traffic = Signal(str, str)
    automation_reply = Signal(str, object, str)
    disconnecting_changed = Signal(bool)
    disconnect_finished = Signal(bool)

    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self.transport = SerialTransport(self)
        self.protocol = ProtocolClient(self.transport, self)
        self._ready = False
        self._disconnecting = False
        self._automation_guard = False
        self._dac_voltage_supported = False
        self._live_dac_supported = False
        self._advanced_control_supported = False
        self._protection_supported = False
        self._extended_limits_supported = False
        self._input_watchdog_supported = False
        self._channel_mode = None
        self._measurement_timer = QTimer(self)
        self._measurement_timer.setInterval(100)
        self._measurement_timer.timeout.connect(self._poll_measurements)
        self._status_timer = QTimer(self)
        self._status_timer.setInterval(500)
        self._status_timer.timeout.connect(self._poll_status)
        self.transport.opened.connect(self._on_port_opened)
        self.transport.closed.connect(self._on_port_closed)
        self.transport.error_occurred.connect(self.error_occurred)
        self.transport.traffic.connect(self.traffic)
        self.protocol.error_occurred.connect(self._protocol_error)
        self.protocol.unsolicited_line.connect(
            lambda line: self._protocol_error(f"收到未匹配响应: {line}")
        )

    @Slot(str)
    def _protocol_error(self, message: str) -> None:
        self.error_occurred.emit(message)
        if self._automation_guard and self.is_connected and not self._disconnecting:
            # USB CDC replies are untagged. A timeout can shift the remaining replies by one query.
            self.transport.close()

    @staticmethod
    def available_ports() -> list[PortDescriptor]:
        return SerialTransport.available_ports()

    @property
    def is_connected(self) -> bool:
        return self._ready and self.transport.is_open

    @property
    def disconnecting(self) -> bool:
        return self._disconnecting

    @property
    def protection_supported(self) -> bool:
        return self.is_connected and self._protection_supported

    @property
    def maximum_current_a(self) -> float:
        if self._extended_limits_supported and self._channel_mode == "BOTH":
            return DUAL_CHANNEL_CURRENT_MAX_A
        return SINGLE_CHANNEL_CURRENT_MAX_A

    @property
    def protection_ranges(self) -> ProtectionRanges:
        return PROTECTION_RANGES if self._extended_limits_supported else LEGACY_PROTECTION_RANGES

    def connect_to(self, port_name: str) -> None:
        def open_new_port():
            self.connection_changed.emit(False, f"正在连接 {port_name}…")
            self.transport.open(port_name)

        self._disconnect(after=open_new_port)

    def disconnect_device(self) -> None:
        self._disconnect()

    def _disconnect(self, *, after=None) -> None:
        if self._disconnecting:
            return
        if not self.is_connected:
            self.transport.close()
            if after is not None:
                after()
            else:
                self.disconnect_finished.emit(True)
            return

        self._disconnecting = True
        self._stop_polling()
        self.protocol.discard_queued()
        self.disconnecting_changed.emit(True)

        def failed(message: str) -> None:
            if not self._disconnecting:
                return
            self._disconnecting = False
            self._measurement_timer.start()
            self._status_timer.start()
            self.disconnecting_changed.emit(False)
            self.error_occurred.emit(f"未能确认负载输入已关闭，串口保持连接：{message}")
            self.disconnect_finished.emit(False)

        def confirmed(enabled: bool) -> None:
            if not self._disconnecting:
                return
            if not self.protocol.response_synchronized:
                failed("串口读回已失去同步，请在下位机确认关闭输入")
                return
            self.input_state_updated.emit(enabled)
            if enabled:
                failed("设备仍读回输入开启")
                return
            self._disconnecting = False
            self.transport.close()
            self.disconnecting_changed.emit(False)
            self.disconnect_finished.emit(True)
            if after is not None:
                after()

        self._read_input_after_off(confirmed, failed)

    @Slot(str)
    def _on_port_opened(self, port_name: str) -> None:
        self.connection_changed.emit(False, f"正在识别 {port_name}…")
        self.protocol.query(
            "*IDN?",
            self._accept_identity,
            errback=self._identity_failed,
            timeout_ms=1000,
            key="identity",
        )

    def _accept_identity(self, line: str) -> None:
        try:
            identity = parse_identity(line)
        except ResponseError as exc:
            self._identity_failed(str(exc))
            return
        if not identity.upper().startswith("ELECTRONICLOAD,"):
            self._identity_failed(f"所选串口不是电子负载: {identity}")
            return
        self._ready = True
        self._dac_voltage_supported = self._supports_dac_voltage(identity)
        self._live_dac_supported = self._supports_live_dac(identity)
        self._advanced_control_supported = self._supports_advanced_controls(identity)
        self._protection_supported = self._firmware_at_least(identity, (0, 3, 7))
        self._extended_limits_supported = self._firmware_at_least(identity, (0, 3, 8))
        self._input_watchdog_supported = self._firmware_at_least(identity, (0, 3, 10))
        self.identity_changed.emit(identity)
        self.dac_capability_changed.emit(self._dac_voltage_supported)
        self.live_dac_capability_changed.emit(self._live_dac_supported)
        self.advanced_control_capability_changed.emit(self._advanced_control_supported)
        self.connection_changed.emit(True, f"已连接 {self.transport.port_name}")
        if self._disconnecting or not self.is_connected:
            return
        self._measurement_timer.start()
        self._status_timer.start()
        self._poll_measurements()
        self._poll_status()
        self._poll_dac_voltages()
        self._poll_advanced_controls()

    @staticmethod
    def _supports_dac_voltage(identity: str) -> bool:
        try:
            version = tuple(int(part) for part in identity.split(",")[3].split("."))
        except (IndexError, ValueError):
            return False
        return version >= (0, 2, 0)

    @staticmethod
    def _supports_advanced_controls(identity: str) -> bool:
        try:
            version = tuple(int(part) for part in identity.split(",")[3].split("."))
        except (IndexError, ValueError):
            return False
        return version >= (0, 3, 0)

    @staticmethod
    def _supports_live_dac(identity: str) -> bool:
        try:
            version = tuple(int(part) for part in identity.split(",")[3].split("."))
        except (IndexError, ValueError):
            return False
        return version >= (0, 3, 6)

    @staticmethod
    def _firmware_at_least(identity: str, minimum: tuple[int, int, int]) -> bool:
        try:
            version = tuple(int(part) for part in identity.split(",")[3].split("."))
        except (IndexError, ValueError):
            return False
        return version >= minimum

    def _identity_failed(self, message: str) -> None:
        self.error_occurred.emit(f"设备识别失败: {message}")
        self.transport.close()

    @Slot()
    def _on_port_closed(self) -> None:
        was_ready = self._ready
        closing_input = self._disconnecting
        self._disconnecting = False
        self._ready = False
        self._dac_voltage_supported = False
        self._live_dac_supported = False
        self._advanced_control_supported = False
        self._protection_supported = False
        self._extended_limits_supported = False
        self._input_watchdog_supported = False
        self._channel_mode = None
        self.dac_capability_changed.emit(False)
        self.live_dac_capability_changed.emit(False)
        self.advanced_control_capability_changed.emit(False)
        self._stop_polling()
        self.protocol.clear()
        self.connection_changed.emit(False, "连接已断开" if was_ready else "未连接")
        if closing_input:
            self.disconnecting_changed.emit(False)
            self.error_occurred.emit("电子负载连接已中断，输入关闭状态未确认")
            self.disconnect_finished.emit(False)

    def _stop_polling(self) -> None:
        self._measurement_timer.stop()
        self._status_timer.stop()

    @Slot()
    def _poll_measurements(self) -> None:
        if self.is_connected and not self._disconnecting:
            self.protocol.query(
                "MEAS:ALL?",
                self._accept_measurements,
                key="poll-measurements",
            )

    def _accept_measurements(self, line: str) -> None:
        received = time.monotonic()
        received_at = datetime.now(timezone.utc)
        snapshot = replace(parse_measurements(line), received_monotonic_s=received, received_at=received_at)
        self.measurements_updated.emit(snapshot)

    @Slot()
    def _poll_status(self) -> None:
        if self.is_connected and not self._disconnecting:
            self.protocol.query("STAT?", self._accept_status, key="poll-status")

    def _accept_status(self, line: str) -> None:
        status = parse_status(line)
        self.status_updated.emit(status)
        if self._disconnecting:
            return
        self.protocol.query("INP?", self._accept_input_state, key="poll-input")
        self._poll_dac_voltages()
        self._poll_advanced_controls()
        if self.protection_supported:
            self.protocol.query(
                "DIAG:LIM?",
                lambda response: self.current_limit_updated.emit(parse_current_limit(response)),
                errback=lambda _: self.current_limit_updated.emit(None),
                key="poll-current-limit",
            )

    def _accept_input_state(self, line: str) -> None:
        self.input_state_updated.emit(parse_switch_state(line))

    def _poll_dac_voltages(self) -> None:
        if self.is_connected and self._dac_voltage_supported:
            self.protocol.query(
                "DIAG:DAC:VOLT?",
                self._accept_dac_voltages,
                key="poll-dac-voltages",
            )
            if self._live_dac_supported:
                self.protocol.query(
                    "DIAG:DAC:MODE?",
                    self._accept_dac_mode,
                    key="poll-dac-mode",
                )

    def _accept_dac_voltages(self, line: str) -> None:
        self.dac_voltages_updated.emit(parse_dac_voltages(line))

    def _accept_dac_mode(self, line: str) -> None:
        mode = line.strip().upper()
        if mode not in ("AUTO", "MANUAL"):
            raise ResponseError(f"无效的 DAC 模式: {line!r}")
        self.dac_mode_updated.emit(mode)

    def _poll_advanced_controls(self) -> None:
        if not self.is_connected or not self._advanced_control_supported:
            return
        self.protocol.query(
            "SOUR:CHAN?",
            self._accept_channel_mode,
            key="poll-channel-mode",
        )
        self.protocol.query(
            "FAN:DUTY?",
            lambda line: self.fan_duty_updated.emit(parse_fan_duty(line)),
            key="poll-fan-duty",
        )

    def _accept_channel_mode(self, line: str) -> str:
        mode = parse_channel_mode(line)
        self._channel_mode = mode
        self.channel_mode_updated.emit(mode)
        return mode

    def set_current(self, amps: float) -> None:
        if not self._require_connection():
            return
        try:
            command = format_current_command(amps, maximum_a=self.maximum_current_a)
        except ValueError as exc:
            self.error_occurred.emit(str(exc))
            return
        self._run_control(
            command,
            lambda: self.protocol.query(
                "SOUR:CURR?",
                lambda line: self._verify_current(line, amps),
            ),
        )

    def _verify_current(self, line: str, requested: float) -> None:
        actual = parse_current(line)
        if abs(actual - requested) > 0.00011:
            self.error_occurred.emit(
                f"电流设定读回不一致：请求 {requested:.4f} A，实际 {actual:.4f} A"
            )
        self._poll_status()

    def set_input(self, enabled: bool) -> None:
        if not self._require_connection():
            return
        command = "INP ON" if enabled else "INP OFF"
        self._run_control(
            command,
            lambda: self.protocol.query(
                "INP?",
                lambda line: self._verify_input(line, enabled),
            ),
        )

    def _verify_input(self, line: str, requested: bool) -> None:
        actual = parse_switch_state(line)
        self.input_state_updated.emit(actual)
        if actual != requested:
            self.error_occurred.emit("负载输入状态与请求不一致")
        self._poll_status()

    def set_channel_mode(self, mode: str) -> None:
        if self._automation_guard:
            self.error_occurred.emit("自动测试正在使用电子负载")
            return
        if not self._require_advanced_control_support():
            return
        try:
            command = format_channel_mode_command(mode)
        except ValueError as exc:
            self.error_occurred.emit(str(exc))
            return
        # A mode change is deliberately non-seamless: first disable and verify
        # the load, then change the DAC routing. The load remains disabled and
        # requires a separate explicit ON command from the operator.
        self._run_control(
            "INP OFF",
            lambda: self.protocol.query(
                "INP?",
                lambda line: self._after_input_disabled_for_mode(line, command, mode),
            ),
        )

    def _after_input_disabled_for_mode(self, line: str, command: str, mode: str) -> None:
        enabled = parse_switch_state(line)
        self.input_state_updated.emit(enabled)
        if enabled:
            self.error_occurred.emit("通道切换前无法确认负载已关闭")
            return
        self._run_control(
            command,
            lambda: self.protocol.query(
                "SOUR:CHAN?",
                lambda response: self._verify_channel_mode(response, mode),
            ),
        )

    def _verify_channel_mode(self, line: str, requested: str) -> None:
        actual = self._accept_channel_mode(line)
        if actual != requested.strip().upper():
            self.error_occurred.emit(f"输出通道模式读回不一致：请求 {requested}，实际 {actual}")
        self._poll_status()

    def set_fan_duty(self, duty_percent: float) -> None:
        if not self._require_advanced_control_support():
            return
        try:
            command = format_fan_duty_command(duty_percent)
        except ValueError as exc:
            self.error_occurred.emit(str(exc))
            return
        self._run_control(
            command,
            lambda: self.protocol.query(
                "FAN:DUTY?",
                lambda line: self._verify_fan_duty(line, duty_percent),
            ),
        )

    def _verify_fan_duty(self, line: str, requested: float) -> None:
        actual = parse_fan_duty(line)
        self.fan_duty_updated.emit(actual)
        if abs(actual - requested) > 0.11:
            self.error_occurred.emit(
                f"风扇占空比读回不一致：请求 {requested:.1f}%，实际 {actual:.1f}%"
            )

    def clear_fault(self) -> None:
        if self._require_connection():
            self._run_control("SYST:FAULT:CLEAR", self._poll_status)

    def read_protection_thresholds(self) -> None:
        self._query_protection("SYST:PROT?")

    def set_protection_thresholds(self, thresholds: ProtectionThresholds) -> None:
        try:
            command = format_protection_command(thresholds, ranges=self.protection_ranges)
        except ValueError as exc:
            self.protection_error.emit(str(exc))
            return
        self._query_protection(command)

    def restore_protection_thresholds(self) -> None:
        self._query_protection("SYST:PROT:DEF")

    def _query_protection(self, command: str) -> None:
        if self._disconnecting:
            self.protection_error.emit("正在关闭负载输入")
            return
        if self._automation_guard and command != "SYST:PROT?":
            self.protection_error.emit("自动测试期间禁止修改保护参数")
            return
        if not self.protection_supported:
            self.protection_error.emit("保护阈值设置需要连接固件 0.3.7 或更新版本")
            return
        self.protocol.query(
            command, self._accept_protection, errback=self.protection_error.emit
        )

    def _accept_protection(self, line: str) -> None:
        try:
            thresholds = parse_protection_thresholds(line)
        except ResponseError as exc:
            self.protection_error.emit(str(exc))
            return
        self.protection_thresholds_updated.emit(thresholds)

    def set_dac_voltage(self, channel: int, volts: float) -> None:
        if not self._require_dac_voltage_support():
            return
        try:
            command = format_dac_voltage_command(channel, volts)
        except ValueError as exc:
            self.error_occurred.emit(str(exc))
            return
        self._run_control(command, self._poll_dac_voltages)

    def zero_dac(self) -> None:
        if self._require_dac_voltage_support():
            self._run_control("DIAG:DAC:ZERO", self._poll_dac_voltages)

    def reset_device(self) -> None:
        if self._automation_guard:
            self.error_occurred.emit("自动测试正在使用电子负载")
            return
        if self._require_connection():
            self.protocol.command("*RST")
            QTimer.singleShot(100, self._poll_status)

    def _run_control(self, command: str, verified_action: Callable[[], None]) -> None:
        if self._disconnecting:
            self.error_occurred.emit("正在关闭负载输入")
            return
        if self._automation_guard and command != "INP OFF":
            self.error_occurred.emit("自动测试正在使用电子负载")
            return
        self._send_control(command, verified_action, self.error_occurred.emit)

    def _send_control(self, command: str, verified_action: Callable[[], None], failure: Callable[[str], None]) -> None:
        self.protocol.command(command)
        self.protocol.query(
            "SYST:ERR?",
            lambda line: self._after_control_error(line, verified_action, failure), errback=failure,
        )

    def _after_control_error(self, line: str, verified_action: Callable[[], None], failure: Callable[[str], None]) -> None:
        result = parse_device_error(line)
        if result.is_error:
            failure(f"设备拒绝命令 [{result.code}]: {result.message}")
            self._poll_status()
            return
        verified_action()

    def set_automation_guard(self, active: bool) -> None:
        self._automation_guard = active

    def read_automation_state(self, token: str, *, watched_input: bool = False) -> None:
        """Read one correlated instrument snapshot over the existing SCPI queue."""
        if self._disconnecting:
            self.automation_reply.emit(token, None, "正在关闭负载输入")
            return
        if not self.is_connected:
            self.automation_reply.emit(token, None, "电子负载已断开")
            return
        commands = [
            ("input_enabled", "INP?", parse_switch_state),
            ("status", "STAT?", lambda value: asdict(parse_status(value))),
            ("protection", "SYST:PROT?", lambda value: asdict(parse_protection_thresholds(value))),
            ("channel", "SOUR:CHAN?", str.strip),
            ("dac_mode", "DIAG:DAC:MODE?", str.strip),
            ("diagnostics", "DIAG:MEAS?", str.strip),
        ]
        if watched_input and self._input_watchdog_supported:
            commands.append(("input_watchdog", "SYST:WDOG?", self._parse_input_watchdog))
        queries = iter(commands)
        values = {"maximum_current_a": self.maximum_current_a}

        def failed(message):
            self._protocol_error(str(message))
            self.automation_reply.emit(token, None, str(message))

        def next_query():
            if self._disconnecting:
                self.automation_reply.emit(token, None, "正在关闭负载输入")
                return
            item = next(queries, None)
            if item is None:
                self.automation_reply.emit(token, values, "")
                return
            name, command, parse = item

            def received(line):
                values[name] = parse(line)
                next_query()

            self.protocol.query(command, received, errback=failed)

        next_query()

    @staticmethod
    def _parse_input_watchdog(line: str) -> dict:
        timeout_ms, trips = map(int, line.split(","))
        return {"timeout_ms": timeout_ms, "trips": trips}

    def automation_set_current(self, token: str, amps: float) -> None:
        if not self._require_automation_control(token):
            return

        def failed(error):
            self._automation_control_error(token, error)

        def received(line):
            self.automation_reply.emit(token, {"amps": float(line)}, "")

        self._send_control(f"SOUR:CURR {amps:.4f}",
                           lambda: self.protocol.query("SOUR:CURR?", received, errback=failed), failed)

    def automation_watchdog(self, token: str, *, start: bool) -> None:
        if not self._require_automation_control(token):
            return

        def failed(error):
            self._automation_control_error(token, error)

        def received(line):
            if line != "1":
                self.automation_reply.emit(token, None, f"负载看门狗未接受命令（{line}）")
            elif start:
                self.protocol.query("INP?", verify_enabled, errback=failed)
            else:
                self.automation_reply.emit(token, {}, "")

        def verify_enabled(line):
            enabled = parse_switch_state(line)
            self.input_state_updated.emit(enabled)
            self.automation_reply.emit(token, {"input_enabled": enabled}, "")

        self.protocol.query("INP:WDOG ON" if start else "INP:WDOG:KEEP", received, errback=failed)

    def _require_automation_control(self, token: str) -> bool:
        if self._automation_guard and self.is_connected and not self._disconnecting:
            return True
        self.automation_reply.emit(token, None, "当前无法执行自动负载控制")
        return False

    def _automation_control_error(self, token: str, error: str) -> None:
        self._protocol_error(str(error))
        self.automation_reply.emit(token, None, str(error))

    def automation_input_off(self, token: str) -> None:
        if not self.is_connected:
            self.automation_reply.emit(token, None, "无法确认输入关闭，电子负载已断开")
            return
        if self._disconnecting:
            self.automation_reply.emit(token, None, "正在关闭负载输入")
            return

        def failed(message):
            self._protocol_error(str(message))
            self.automation_reply.emit(token, None, str(message))

        def received(enabled):
            self.input_state_updated.emit(enabled)
            self.automation_reply.emit(token, {"input_enabled": enabled}, "")

        self.protocol.discard_queued()
        self._read_input_after_off(received, failed)

    def _read_input_after_off(self, received: Callable[[bool], None], failure: Callable[[str], None]) -> None:
        def readback(line):
            received(parse_switch_state(line))

        self._send_control("INP OFF", lambda: self.protocol.query("INP?", readback, errback=failure), failure)

    def _require_connection(self) -> bool:
        if self._disconnecting:
            self.error_occurred.emit("正在关闭负载输入")
            return False
        if self.is_connected:
            return True
        self.error_occurred.emit("请先连接电子负载")
        return False

    def _require_dac_voltage_support(self) -> bool:
        if not self._require_connection():
            return False
        if self._dac_voltage_supported:
            return True
        self.error_occurred.emit("当前固件不支持单通道 DAC 电压控制，请升级到 0.2.0 或更高版本")
        return False

    def _require_advanced_control_support(self) -> bool:
        if not self._require_connection():
            return False
        if self._advanced_control_supported:
            return True
        self.error_occurred.emit("当前固件不支持通道模式和风扇控制，请升级到 0.3.0 或更高版本")
        return False
