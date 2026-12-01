from collections import deque
from dataclasses import replace
import csv
import json
from math import isnan
from pathlib import Path
from tempfile import TemporaryDirectory, mkstemp
from time import monotonic
import unittest
from unittest.mock import patch

from PySide6.QtCore import QEventLoop, QObject, QSettings, QThread, QTimer, Qt, Signal, Slot
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QDialog, QFileDialog, QLineEdit, QMessageBox, QToolButton

from electronic_load_gui.devices.drpd.capture_client import CaptureClient
from electronic_load_gui.devices.drpd.protocol_client import DrpdProtocolClient
from electronic_load_gui.main_window import MainWindow
from electronic_load_gui.protocols.usb_pd import parse_capture
from electronic_load_gui.services.capture_file import CaptureJournal, CaptureReader
from electronic_load_gui.services.analysis_service import AnalysisService
from electronic_load_gui.services.log_service import Annotation, LogService
from electronic_load_gui.services.session_package import SessionPackage
from electronic_load_gui.services.sink_capabilities import SinkRequest
from electronic_load_gui.services.source_inquiry import InquiryRequest
from electronic_load_gui.services.telemetry_service import AnalogSample
from electronic_load_gui.services.trigger_service import TriggerService
from electronic_load_gui.usb_pd_workspace import PdPage
from electronic_load_gui.pd_views import CaptureTableModel
from protocol_m7_fixtures import capture_wire, parse_wire, synthetic_mixed_wire
from test_usb_pd import FIXTURES, synthetic_message


class SimulatedDrpdTransport(QObject):
    bytes_received = Signal(bytes)
    closed = Signal()
    error_occurred = Signal(str)
    opened = Signal(str)
    remove_device = Signal()

    def __init__(self, parent, wires):
        super().__init__(parent)
        self.wires = wires
        self.queue = deque()
        self.is_open = False
        self.enabled = False
        self.opens = 0
        self.commands = []
        self.role = "SINK"
        self.vbus_status = "ENABLED,NONE,NONE"
        self.sink_state = "PE_SNK_READY"
        self.source_pdos = ("FIXED,5,3,", "SPR_PPS,5,11,5,", "EPR_AVS,15,28,140", "SPR_AVS,9,20,5,3")
        self.contract = ("FIXED,5,3", 5000, 3000)
        self.request_status = "ACCEPTED,0,5000,3000"
        self.on_sink_request = None
        self.inquiry_status = "NONE,0,UNKNOWN,0,0,0"
        self.inquiry_response = b"\x11\x22\x33\x44"
        self.inquiry_id = 0
        self.inquiry_clock = 1000
        self.on_inquiry = None
        self.remove_device.connect(self.unplug)

    def open(self, port):
        self.opens += 1
        self.is_open = True
        self.opened.emit(port)
        return True

    def close(self):
        if self.is_open:
            self.is_open = False
            self.closed.emit()

    @Slot()
    def unplug(self):
        self.close()
        self.error_occurred.emit("设备已拔出")

    def write_bytes(self, data):
        command = data.decode("ascii").strip()
        self.commands.append(command)
        responses = {"*IDN?": '"MTA",Dr.PD,test,1.0.0-beta.1', "BUS:CC:CAP:CYCLETIME?": "10",
                     "BUS:CC:CAP:EN?": "ON" if self.enabled else "OFF", "SINK:STATUS?": self.sink_state,
                     "SINK:EPR:EN?": "ON", "SINK:CAP:EPR:COUNT?": "0", "BUS:CC:CAP:COUNT?": str(len(self.queue)),
                     "MEAS:ALL?": "4974734490,5.11,0.00,1.72,0.01,0.01,0.01,2.95,0.01,1.63,4974731430,6,34",
                     "BUS:CC:ROLE?": f"{self.role},ATTACHED,DUT,CC1,USDS,CC1", "BUS:VBUS:STAT?": self.vbus_status,
                     "BUS:VBUS:OVPT?": "48", "BUS:VBUS:OCPT?": "5", "SINK:STATUS:ERROR?": "0",
                     "TRIG:STAT?": "IDLE", "TRIG:EV:COUNT?": "0", "TRIG:EV:TYPE?": "OFF",
                     "TRIG:EV:THRESH?": "1", "TRIG:EV:SEND?": "ANY", "TRIG:EV:MSGTYPE:FILT?": "",
                     "TRIG:EV:AUTOREPEAT?": "OFF", "TRIG:SYNC:MODE?": "PULSE_HIGH", "TRIG:SYNC:PULSE?": "1000",
                     "SINK:PDO:COUNT?": str(len(self.source_pdos)), "SINK:STATUS:PDO?": self.contract[0],
                     "SINK:STATUS:VOLTAGE?": str(self.contract[1]), "SINK:STATUS:CURRENT?": str(self.contract[2]),
                     "SINK:REQUEST:STATUS?": self.request_status, "SYST:ERR?": '0,"No error"',
                     "SYST:TIMESTAMP?": str(self.inquiry_clock), "SINK:INQ:STAT?": self.inquiry_status}
        if command in responses:
            response = (responses[command] + "\n").encode("ascii")
        elif command.startswith("SINK:PDO? "):
            response = (self.source_pdos[int(command.split()[-1])] + "\n").encode("ascii")
        elif command == "BUS:CC:CAP:DATA?":
            response = self.queue.popleft() if self.queue else b"-200\n"
        elif command == "SINK:INQ:RESP?":
            body = self.inquiry_response
            size = str(len(body)).encode("ascii")
            response = b"#" + str(len(size)).encode("ascii") + size + body + b"\n"
        else:
            if command == "BUS:CC:CAP:EN ON":
                self.enabled = True
            elif command == "BUS:CC:CAP:EN OFF":
                self.enabled = False
            elif command.startswith("BUS:CC:ROLE "):
                self.role = command.split()[-1]
            elif command.startswith("SINK:INQ "):
                self.inquiry_id += 1
                token = command.split(" ", 1)[1].split(",", 1)[0]
                if self.on_inquiry is None:
                    category, response_type = (2, 1)
                    if token == "GET_COUNTRY_INFO":
                        self.inquiry_response = b"CN\x00\x00"
                        category, response_type = (0, 13)
                    if token == "GET_SOURCE_CAP" and self.enabled:
                        for record in parse_wire(b"".join(self.wires)):
                            message = parse_capture(record)
                            if getattr(getattr(message, "message_type", None), "name", None) == "Source_Capabilities":
                                self.inquiry_response = message.body
                                self.inquiry_clock = record.end_timestamp_us
                                break
                    self.inquiry_status = f"RESPONSE,{self.inquiry_id},{token},{category},{response_type},{len(self.inquiry_response)}"
                else:
                    self.on_inquiry(token)
                if token == "GET_SOURCE_CAP" and self.enabled:
                    self.queue.extend(self.wires)
            elif command.startswith("SINK:PDO ") and self.on_sink_request is not None:
                self.on_sink_request(command.split()[1])
            return self.is_open
        QTimer.singleShot(0, self, lambda: self.bytes_received.emit(response) if self.is_open else None)
        return self.is_open


class PdWorkspaceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        directory = TemporaryDirectory(dir=Path.cwd())
        self.addCleanup(directory.cleanup)
        self.directory = Path(directory.name)
        self.settings = QSettings(str(self.directory / "ui.ini"), QSettings.Format.IniFormat)
        wires = tuple(bytes.fromhex(line) for line in (FIXTURES / "usb_pd_m7_cuktech10mini_blocks.txt").read_text().splitlines())
        self.transport = None

        def device_factory(parent):
            device = QObject(parent)
            device.transport = SimulatedDrpdTransport(device, wires)
            self.transport = device.transport
            device.protocol = DrpdProtocolClient(device.transport, device, timeout_ms=250)
            device.capture = CaptureClient(device.protocol, device, max_records_per_drain=8)
            return device

        self.enterContext(patch("electronic_load_gui.services.device_service.tempfile.mkstemp",
                                side_effect=lambda **kw: mkstemp(**kw, dir=self.directory)))
        self.enterContext(patch("electronic_load_gui.services.device_service.DeviceService.available_ports",
                                return_value=[("COM99", "COM99 — DRPD 模拟")]))
        self.window = MainWindow(settings=self.settings, drpd_device_factory=device_factory)
        self.ws = self.window.pd_workspace
        self.addCleanup(self._close)

    def _close(self):
        self.ws.shutdown()
        self.wait(lambda: not self.ws.running)
        self.window._closing = True
        self.window.close()

    def wait(self, predicate, *, limit=4.0):
        deadline = monotonic() + limit
        while not predicate() and monotonic() < deadline:
            loop = QEventLoop()
            QTimer.singleShot(10, loop.quit)
            loop.exec()
        self.assertTrue(predicate(), f"Live {self.ws.device.state!r}; replay {self.ws._replay!r}")

    def test_bundled_example_replays_and_exports_without_hardware(self):
        self.settings.setValue("pd/open_dir", str(self.directory))
        settings = next(button.menu() for button in self.window.findChildren(QToolButton) if button.text() == "设置")
        next(action for action in settings.actions() if action.text() == "打开 USB PD 离线示例").trigger()
        self.wait(lambda: self.ws._replay.state == "ready")
        self.assertEqual(self.ws.current_page, PdPage.REPLAY)
        self.assertEqual(self.ws.device.state.connection, "disconnected")
        self.assertEqual(self.settings.value("pd/open_dir"), str(self.directory))
        self.assertIn("构造数据", self.ws.capture_summary.text())

        self.ws.play.click()
        self.wait(lambda: self.ws._replay.state == "ended" and self.ws.replay_model.rowCount() == 5)
        example = self.ws.replay_model.rows
        self.assertEqual(example[1].power.rdo.selected_pdo.voltage_max_mv, 9000)
        self.assertEqual(example[-1].crc, "invalid")
        self.assertTrue(all(event.provenance == "synthetic" for event in example))

        target = self.directory / "example.csv"
        self.ws.export_capture("replay", "csv", target)
        self.wait(target.is_file)
        self.assertIn("Request", target.read_text(encoding="utf-8"))

    def test_switch_retains_running_capture_and_independent_port_ownership(self):
        self.assertEqual(self.window.workspace_stack.currentIndex(), 0)
        self.window.workspace_manager.select(1)
        self.ws._page_actions[PdPage.DEVICE].trigger()
        self.ws.connect_button.click()
        self.wait(lambda: self.ws.device.state.connection == "connected" and self.ws.device.state.epr_config == "ON")
        self.assertIsNot(self.transport.thread(), QThread.currentThread())
        self.ws._page_actions[PdPage.OVERVIEW].trigger()
        self.ws.go.trigger()
        self.wait(lambda: self.ws.device.state.capture == "running")
        self.ws.query.trigger()
        self.window.workspace_manager.select(0)
        for _ in range(6):
            self.window.workspace_manager.select(1)
            self.window.workspace_manager.select(0)
        self.wait(lambda: self.ws.live_model.rowCount() == 48)
        self.wait(lambda: any(row.inquiry is not None and row.record is not None for row in self.ws.live_model.rows))
        self.assertEqual(self.ws.live_model.rowCount(), 48)
        self.assertIn("采集中", self.window.pd_status.text())
        self.assertEqual(self.transport.opens, 1)
        self.window.port_combo.addItem("COM99", "COM99")
        self.window.port_combo.setCurrentIndex(self.window.port_combo.findData("COM99"))
        self.window.connect_button.click()
        self.assertFalse(self.window.device.transport.is_open)
        self.assertIn("正由 USB PD", self.window.connection_error_text.toPlainText())
        self.window.workspace_manager.select(1)
        self.assertEqual(self.ws.current_page, PdPage.OVERVIEW)
        first = self.ws.filter.index(0, 0)
        self.ws.table.doubleClicked.emit(first)
        self.assertEqual(self.ws.current_page, PdPage.ANALYSIS)
        self.assertEqual(self.ws._current_event().index, 1)
        self.ws._page_actions[PdPage.OVERVIEW].trigger()
        self.ws.capture_toggle.trigger()
        self.wait(lambda: self.ws.device.state.capture == "idle" and self.ws.device.state.device_capture is False)
        metrics = self.ws.device.state.metrics
        self.assertEqual((metrics.received, metrics.analyzed, metrics.archived), (48, 48, 48))
        self.assertEqual((metrics.pending, metrics.peak_pending), (0, 8))
        self.assertGreater(metrics.analysis_ns, 0)
        self.assertEqual(metrics.crc_unavailable, sum(e.crc == "unavailable" for e in self.ws.live_model.rows))
        self.ws.clear_display.trigger()
        self.assertEqual(self.ws.live_model.rowCount(), 0)
        destination = self.directory / "live.drpd"
        self.ws.export_capture("live", "raw", destination)
        self.wait(lambda: destination.exists() and not self.ws._exporting)
        with CaptureReader(destination) as reader:
            self.assertEqual(len(tuple(reader)), 48)
            self.assertNotIn("trigger", reader.metadata)
        self.assertFalse(any(command.startswith("TRIG:") for command in self.transport.commands))
        self.assertFalse(any(action.text() == "Trigger" for action in self.ws._page_actions.values()))
        self.transport.remove_device.emit()
        self.wait(lambda: self.ws.device.state.connection == "error" and "拔出" in self.ws.device.state.error)
        self.ws.device.connect_port("COM99")
        self.wait(lambda: self.ws.device.state.connection == "connected")
        self.assertEqual(self.transport.opens, 2)
        self.assertEqual(self.settings.value("workspace/active"), "usb_pd")

    def test_workspace_menu_keyboard_selection_and_startup_restore(self):
        self.assertEqual(self.window.workspace_stack.currentIndex(), 0)
        self.window.show()
        self.addCleanup(self.window.hide)
        selector = self.window.workspace_selector
        menu = selector.menu()
        menu.popup(selector.mapToGlobal(selector.rect().bottomLeft()))
        self.wait(menu.isVisible)
        self.app.processEvents()
        for action in menu.actions():
            button = action.defaultWidget()
            self.assertGreaterEqual(button.height(), button.layout().sizeHint().height())
        menu.setActiveAction(menu.actions()[0])
        QTest.keyClick(menu, Qt.Key.Key_Down)
        QTest.keyClick(menu, Qt.Key.Key_Return)
        self.wait(lambda: self.window.workspace_stack.currentIndex() == 1)
        self.assertFalse(menu.isVisible())
        self.ws._page_actions[PdPage.VDM].trigger()
        self.ws.set_auto_follow(False)
        self.ws.measurements._layout_actions["CC Lines"].setChecked(False)
        self.ws.measurements._layout_actions["实时波形"].setChecked(False)
        self.ws._detail_action.setChecked(False)
        self.ws._list_action.setChecked(False)
        self.settings.sync()
        restored_settings = QSettings(self.settings.fileName(), QSettings.Format.IniFormat)
        restored = MainWindow(settings=restored_settings)
        self.addCleanup(restored.close)
        self.assertEqual(restored.workspace_stack.currentIndex(), 1)
        self.assertEqual(restored.pd_workspace.current_page, PdPage.VDM)
        self.assertFalse(restored.pd_workspace._follow)
        self.assertFalse(restored.pd_workspace.measurements._layout_actions["CC Lines"].isChecked())
        self.assertFalse(restored.pd_workspace.measurements._layout_actions["实时波形"].isChecked())
        self.assertFalse(restored.pd_workspace._detail_action.isChecked())
        self.assertFalse(restored.pd_workspace._list_action.isChecked())
        self.assertEqual(restored.pd_workspace.device.state.connection, "disconnected")
        self.assertFalse(restored.pd_workspace.running)

    def test_measurement_timeline_and_persistent_history(self):
        self.window.show()
        self.window.workspace_manager.select(1)
        self.ws._page_actions[PdPage.DEVICE].trigger()
        self.ws.connect_button.click()
        self.wait(lambda: self.ws._telemetry.sample is not None)
        self.assertEqual(self.ws._telemetry.sample.voltage, 5.11)
        self.assertEqual(self.ws.measurements._values["dut_cc1"].text(), "1.72 V")
        self.ws._page_actions[PdPage.OVERVIEW].trigger()
        stream = self.directory / "stream.csv"
        self.ws.device.start_stream.emit(stream)
        self.ws.go.trigger()
        self.wait(lambda: self.ws.device.state.capture == "running")
        self.ws.query.trigger()
        self.wait(lambda: self.ws.live_model.rowCount() == 48)
        self.ws._page_actions[PdPage.TIMESTRIP].trigger()
        self.ws._select_timeline_frame(3)
        selected = self.ws._current_event()
        self.assertEqual(selected.index, 3)
        self.assertTrue(self.ws.timestrip._marker.isVisible())
        self.ws._annotate(selected, Annotation(True, "测试备注"))
        self.wait(lambda: self.ws.live_model.annotation(selected).flagged)
        self.ws.flag_filter.setCurrentIndex(1)
        self.ws._apply_filter()
        self.assertEqual(self.ws.filter.rowCount(), 1)
        self.ws.halt.trigger()
        self.wait(lambda: self.ws.device.state.capture == "idle" and not self.ws._stream_path)
        with stream.open(encoding="utf-8-sig", newline="") as file:
            self.assertEqual(len(list(csv.DictReader(file))), 48)
        self.ws._page_actions[PdPage.HISTORY].trigger()
        self.wait(lambda: self.ws.history.table.rowCount() == 48)
        self.ws.history.table.selectRow(2)
        self.ws.history.open_selected()
        self.wait(lambda: self.ws._current_event() is not None and self.ws._current_event().index == 3
                  and self.ws._dataset == "replay")
        self.wait(lambda: self.ws.replay_model.annotation(self.ws._current_event()).note == "测试备注")
        self.transport.remove_device.emit()
        self.wait(lambda: self.ws._telemetry.sample is None)
        self.assertEqual(self.ws.measurements._values["voltage"].text(), "—")

    def test_session_package_import_recovers_annotation_and_timeline(self):
        self.window.show()
        self.window.workspace_manager.select(1)
        path = self.directory / "sample.drpd-session"
        session = "c" * 32
        with CaptureReader(FIXTURES / "usb_pd_real.json") as reader:
            record = next(iter(reader)).record
        event = AnalysisService().consume(1, record, "real", session, 1)
        with LogService(self.directory / "source.sqlite3") as history:
            history.start(session, {"capture_cycle_ns": 10.0})
            history.add((event,))
            history.add_sample(session, AnalogSample.parse(
                f"{event.timestamp_us},5.11,0.31,1.72,0,0,0,2.95,0,1.63,4000,12,50"
            ))
            history.annotate(session, 1, Annotation(True, "会话包标注"))
            history.finish(session)
            SessionPackage().export(history, session, path)
        self.ws.open_capture(path)
        self.wait(lambda: self.ws.history.table.rowCount() == 1)
        self.assertEqual(self.ws.history.sessions_box.currentData(), session)
        self.assertIn("会话包标注", self.ws.history.table.item(0, 8).text())
        self.ws.history.table.selectRow(0)
        self.ws.history.open_selected()
        self.wait(lambda: self.ws._current_event() is not None and len(self.ws.timestrip._archived) == 1)
        self.assertEqual(self.ws._current_event().session_id, session)
        plot = self.ws.timestrip.messages
        plot.setXRange(10, 11, padding=0)
        self.wait(lambda: self.ws.timestrip._last_sample_request[0] > event.timestamp_us)
        self.assertGreaterEqual(plot.viewRange()[0][0], 9.9)
        self.assertEqual(self.ws._current_event().index, 1)

    def test_measurement_page_draws_live_samples_before_packet_capture(self):
        self.window.show()
        self.assertFalse(any(action.isVisible() for action in self.window._pd_toolbar_actions))
        self.window.workspace_manager.select(1)
        page = self.ws.measurements
        self.assertEqual(self.ws.current_page, PdPage.OVERVIEW)
        self.assertTrue(all(action.isVisible() for action in self.window._pd_toolbar_actions))
        self.assertIs(self.ws.pages.currentWidget(), self.ws.dashboard)
        self.assertTrue(page.isVisible())
        self.assertTrue(self.ws.message_panel.isVisible())
        self.assertTrue(self.ws.table.isVisible())
        self.assertFalse(self.ws.details.isVisible())
        self.assertTrue(page.waveforms.isVisible())
        self.ws.device.connect_port("COM99")
        self.wait(lambda: self.ws._telemetry.sample is not None and len(page.waveforms._samples) == 1)
        self.assertEqual(self.ws.device.state.capture, "idle")
        self.assertEqual(page._quick_values["voltage"].text(), "5.11 V")
        self.assertEqual(page._values["voltage"].text(), "5.11 V")
        charged = AnalogSample.parse("4975234490,5.10,-0.20,1.72,0,0,0,2.95,0,1.63,4000,12,50")
        self.ws.device.telemetry_sampled.emit(charged)
        currents = page.waveforms._curves[1].getData()[1]
        powers = page.waveforms._curves[2].getData()[1]
        self.assertEqual(list(currents), [0.0, -0.20])
        self.assertAlmostEqual(powers[-1], -1.02)
        delayed = AnalogSample.parse("4978234490,5.10,0.10,1.72,0,0,0,2.95,0,1.63,4000,12,50")
        self.ws.device.telemetry_sampled.emit(delayed)
        self.assertTrue(isnan(page.waveforms._curves[1].getData()[1][-2]))
        self.ws._page_actions[PdPage.MEASUREMENT].trigger()
        self.assertFalse(self.ws.message_panel.isVisible())
        self.assertTrue(page.waveforms.isVisible())
        self.ws.focus_search()
        self.assertEqual(self.ws.current_page, PdPage.OVERVIEW)
        self.assertTrue(self.ws.filter_panel.isVisible())
        self.transport.remove_device.emit()
        self.wait(lambda: not page.waveforms._samples and not self.ws._telemetry.available)
        self.assertEqual(page._values["voltage"].text(), "—")

    def test_observer_connection_reads_status_without_sink_queries(self):
        self.window.workspace_manager.select(1)
        self.ws.device._start_worker()
        self.transport.role = "OBSERVER"
        self.ws.device.connect_port("COM99")
        self.wait(lambda: self.ws.device.state.role == "OBSERVER" and self.ws._telemetry.role is not None)
        self.assertEqual(self.ws.device.state.queue, 0)
        self.assertEqual(self.ws.device.state.device_capture, False)
        self.assertEqual(self.ws.device.state.sink_state, "")
        self.assertFalse(any(command.startswith("SINK:") for command in self.transport.commands))

    def test_capture_filter_can_hide_from_layout_without_clearing_conditions(self):
        self.window.show()
        self.window.workspace_manager.select(1)
        self.ws.show_page(PdPage.ANALYSIS)
        self.ws.keyword.setText("Source_Capabilities")
        action = self.ws._filter_action
        self.assertIn(action, self.ws.layout_button.menu().actions())
        self.assertTrue(self.ws.filter_panel.isVisible())
        action.trigger()
        self.assertFalse(self.ws.filter_panel.isVisible())
        self.assertTrue(self.ws.layout_button.isVisible())
        self.assertTrue(self.ws.note_button.isVisible())
        self.assertEqual(self.ws.keyword.text(), "Source_Capabilities")
        self.ws.show_page(PdPage.OVERVIEW)
        self.ws.show_page(PdPage.ANALYSIS)
        self.assertFalse(self.ws.filter_panel.isVisible())
        self.ws.focus_search()
        self.assertTrue(self.ws.filter_panel.isVisible())
        self.assertTrue(action.isChecked())

    def test_source_inquiry_menu_quotes_parameters_and_reads_binary_result_without_capture(self):
        self.ws.device.connect_port("COM99")
        menu = self.ws.source_menu
        action = menu._actions["GET_COUNTRY_INFO"]
        self.wait(action.isEnabled)
        self.assertIn(menu.menuAction(), self.ws._mode_button.menu().actions())

        def enter_country(dialog):
            dialog.findChild(QLineEdit).setText("cn")
            return QDialog.DialogCode.Accepted

        with patch("electronic_load_gui.inquiry_views.InquiryParametersDialog.exec", enter_country):
            action.trigger()
        self.wait(lambda: "已收到源端响应" in menu._result._status.text())
        self.assertEqual(menu._result._payload.toPlainText(), "43 4E 00 00")
        self.assertIn('SINK:INQ GET_COUNTRY_INFO,"CN"', self.transport.commands)
        self.assertIn("SINK:INQ:RESP?", self.transport.commands)
        self.assertEqual(self.ws.device.state.capture, "idle")
        self.assertEqual(self.ws.device.state.metrics.received, 0)
        self.assertEqual(self.ws.live_model.rowCount(), 1)
        event = self.ws.live_model.rows[0]
        self.assertEqual((event.message_name, event.provenance, event.crc), ("Country_Info", "inquiry", "unavailable"))
        self.assertIn(("国家／地区", "CN"), event.inquiry.fields)
        self.ws.details.set_event(event)
        self.assertIn("43 4E 00 00", self.ws.details.raw.toPlainText().upper())
        self.ws.clear_display.trigger()
        self.assertEqual(self.ws.live_model.rowCount(), 0)

    def test_source_readback_merges_when_matching_frame_arrives_late(self):
        self.ws.device.connect_port("COM99")
        self.wait(lambda: self.ws.device.state.sink_state == "PE_SNK_READY")
        self.ws.device.start_capture.emit()
        self.wait(lambda: self.ws.device.state.capture == "running")
        self.wait(self.ws.source_menu._actions["GET_REVISION"].isEnabled)
        transport = self.transport

        def reply(token):
            transport.inquiry_response = b"\x00\x00\x10\x32"
            transport.inquiry_status = f"RESPONSE,1,{token},2,12,4"
            transport.inquiry_clock = 2000

        transport.on_inquiry = reply
        self.ws.source_menu._actions["GET_REVISION"].trigger()
        self.wait(lambda: self.ws.live_model.rowCount() == 1)
        self.assertIsNone(self.ws.live_model.rows[0].record)
        self.assertIn(("PD 修订版", "3.2"), self.ws.live_model.rows[0].inquiry.fields)
        self.ws.table.setCurrentIndex(self.ws.filter.index(0, 0))
        frame = synthetic_message(0x118C, (0x32100000,))
        transport.queue.append(capture_wire(replace(frame, start_timestamp_us=1500, end_timestamp_us=1600)))
        self.wait(lambda: self.ws.live_model.rowCount() == 1 and self.ws.live_model.rows[0].record is not None)
        row = self.ws.live_model.rows[0]
        self.assertIsNotNone(row.inquiry)
        self.assertEqual(row.crc, "valid")
        self.assertEqual((row.index, row.session_index, self.ws.device.state.metrics.archived), (1, 1, 1))
        self.assertIs(self.ws._current_event(), row)

    def test_source_inquiry_rejects_invalid_parameters_and_requires_pps_contract(self):
        self.ws.device.connect_port("COM99")
        menu = self.ws.source_menu
        self.wait(menu._actions["GET_PPS_STATUS"].isEnabled)
        self.ws.device.send_source_inquiry.emit(InquiryRequest("DISCOVER_MODES", (65536,)))
        self.wait(lambda: "查询参数无效" in menu._result._status.text())
        menu._actions["GET_PPS_STATUS"].trigger()
        self.wait(lambda: "需要当前供电档位为 SPR PPS" in menu._result._status.text())
        self.assertFalse(any(cmd.startswith("SINK:INQ ") for cmd in self.transport.commands))

    def test_source_inquiry_waits_for_new_request_and_handles_unsupported(self):
        self.ws.device.connect_port("COM99")
        menu = self.ws.source_menu
        self.wait(menu._actions["GET_REVISION"].isEnabled)
        self.transport.inquiry_status = "RESPONSE,8,GET_REVISION,2,12,4"
        self.transport.on_inquiry = lambda _: None
        menu._actions["GET_REVISION"].trigger()
        self.wait(lambda: "查询已提交" in menu._result._status.text())
        self.assertTrue(self.ws.device.state.inquiry_busy)
        self.assertFalse(menu._actions["GET_REVISION"].isEnabled())
        self.assertNotIn("SINK:INQ:RESP?", self.transport.commands)
        self.transport.inquiry_status = "NOT_SUPPORTED,9,GET_REVISION,0,0,0"
        self.wait(lambda: "源端不支持此查询" in menu._result._status.text())
        self.assertIn("请求 #9", menu._result._status.text())
        self.assertTrue(menu._actions["GET_REVISION"].isEnabled())

    def test_switching_to_observer_keeps_polling_and_passive_capture(self):
        self.ws.device.connect_port("COM99")
        self.wait(lambda: self.ws.device.state.sink_state == "PE_SNK_READY" and self.ws._telemetry.role is not None)
        sink = self.ws._mode_actions["SINK"]
        observer = self.ws._mode_actions["OBSERVER"]
        self.assertTrue(sink.isChecked())
        with patch.object(QMessageBox, "question", return_value=QMessageBox.StandardButton.Cancel):
            observer.trigger()
        self.assertTrue(sink.isChecked())
        self.assertFalse(observer.isChecked())
        with patch.object(QMessageBox, "question", return_value=QMessageBox.StandardButton.Yes):
            observer.trigger()
        self.wait(lambda: self.ws.device.state.role == "OBSERVER" and not self.ws.device.state.role_changing)
        self.assertTrue(observer.isChecked())
        self.assertEqual(self.ws._mode_button.text(), "模式 · 旁路")
        self.assertEqual(self.ws._telemetry.role.role, "OBSERVER")
        self.assertEqual(self.ws._telemetry.protection.status, "ENABLED")
        self.assertEqual(self.ws.device.state.sink_state, "")
        self.ws.device.start_capture.emit()
        self.wait(lambda: self.ws.device.state.capture == "running")
        self.assertFalse(self.ws.query.isEnabled())
        self.assertTrue(sink.isEnabled())
        self.transport.queue.append(self.transport.wires[0])
        self.wait(lambda: self.ws.live_model.rowCount() == 1)
        after_switch = self.transport.commands[self.transport.commands.index("BUS:CC:ROLE OBSERVER") + 1:]
        self.assertIn("BUS:CC:ROLE?", after_switch)
        self.assertIn("BUS:VBUS:STAT?", after_switch)
        self.assertFalse(any(command.startswith("SINK:") for command in after_switch))
        with patch.object(QMessageBox, "question", return_value=QMessageBox.StandardButton.Yes):
            sink.trigger()
        self.wait(lambda: self.ws.device.state.sink_state == "PE_SNK_READY" and sink.isChecked())
        self.transport.queue.append(self.transport.wires[1])
        self.wait(lambda: self.ws.live_model.rowCount() == 2)
        self.assertEqual(self.ws.device.state.capture, "running")
        self.assertEqual(len({event.session_id for event in self.ws.live_model.rows}), 1)
        self.assertNotIn("BUS:CC:CAP:EN OFF", self.transport.commands)

    def test_mode_menu_opens_pdo_selection_and_switches_from_disabled_with_device_capture_on(self):
        self.window.show()
        self.window.workspace_manager.select(1)
        workspace = self.ws
        button = workspace._mode_button
        menu = button.menu()
        pdo = workspace.pdo_action
        self.assertIn(pdo, menu.actions())
        self.assertNotIn(pdo, workspace._page_menus[PdPage.DEVICE].menu().actions())
        self.assertEqual(pdo.text(), "PDO选择")
        previous = workspace.current_page
        previous_widget = workspace.pages.currentWidget()
        menu.popup(button.mapToGlobal(button.rect().bottomLeft()))
        self.wait(menu.isVisible)
        QTest.mouseClick(menu, Qt.MouseButton.LeftButton, pos=menu.actionGeometry(pdo).center())
        self.wait(workspace.pdo_dialog.isVisible)
        self.assertIs(workspace.pages.currentWidget(), previous_widget)
        self.assertEqual(workspace.current_page, previous)
        self.assertEqual(self.settings.value("pd/page", type=int), int(previous))
        QTest.keyClick(workspace.pdo_dialog, Qt.Key.Key_Escape)
        self.wait(lambda: not workspace.pdo_dialog.isVisible())

        workspace.device._start_worker()
        self.transport.role = "DISABLED"
        self.transport.enabled = True
        workspace.device.connect_port("COM99")
        self.wait(lambda: workspace.device.state.role == "DISABLED" and workspace.device.state.device_capture is True)
        observer = workspace._mode_actions["OBSERVER"]
        self.assertTrue(observer.isEnabled())
        menu.popup(button.mapToGlobal(button.rect().bottomLeft()))
        self.wait(menu.isVisible)
        with patch.object(QMessageBox, "question", return_value=QMessageBox.StandardButton.Yes):
            QTest.mouseClick(menu, Qt.MouseButton.LeftButton, pos=menu.actionGeometry(observer).center())
        self.wait(lambda: workspace.device.state.role == "OBSERVER" and not workspace.device.state.role_changing)
        self.assertTrue(observer.isChecked())
        self.assertTrue(self.transport.enabled)

    def test_mode_readback_survives_invalid_vbus_status(self):
        self.ws.device.connect_port("COM99")
        self.wait(lambda: self.ws.device.state.sink_state == "PE_SNK_READY")
        self.transport.vbus_status = "UNKNOWN,NONE,NONE"
        sink = self.ws._mode_actions["SINK"]
        observer = self.ws._mode_actions["OBSERVER"]
        with patch.object(QMessageBox, "question", return_value=QMessageBox.StandardButton.Yes):
            observer.trigger()
            self.wait(lambda: "VBUS 状态查询失败" in self.ws.device.state.error)
            self.assertTrue(observer.isChecked())
            self.assertTrue(sink.isEnabled())
            sink.trigger()
        self.wait(lambda: self.ws.device.state.role == "SINK" and not self.ws.device.state.role_changing)

    def _read_sink_dialog(self):
        self.ws.device.connect_port("COM99")
        dialog = self.ws.pdo_dialog
        self.wait(lambda: self.ws.device.state.sink_state == "PE_SNK_READY")
        self.ws.pdo_action.trigger()
        self.wait(lambda: dialog.isVisible() and dialog.pdo_list.count() == 4)
        return dialog

    def test_sink_pdos_displays_contract_and_clears_after_disconnect(self):
        page = self._read_sink_dialog()
        self.assertEqual(page.pdo_list.item(0).text(), "#1 Fixed")
        self.assertIn("5.00 V / 3.00 A", page.pdo_list.item(0).toolTip())
        self.assertIn("5.00–11.00 V / 5.00 A", page.pdo_list.item(1).toolTip())
        self.assertIn("140 W", page.pdo_list.item(2).toolTip())
        self.assertEqual(page.pdo_list.currentRow(), 0)
        self.assertTrue(page.voltage.isReadOnly())
        self.assertIn("协商值 FIXED · 5 V · 3 A", page.status.text())
        self.assertFalse(any(command.startswith("SINK:PDO ") for command in self.transport.commands))
        page.pdo_list.setCurrentRow(2)
        self.assertFalse(page.request_button.isEnabled())
        reads = self.transport.commands.count("SINK:PDO:COUNT?")
        page.close_button.click()
        self.assertFalse(page.isVisible())
        self.ws.pdo_action.trigger()
        self.wait(lambda: self.transport.commands.count("SINK:PDO:COUNT?") > reads and page.refresh.isEnabled())
        self.assertEqual(page.pdo_list.currentRow(), 2)
        self.assertFalse(any(command.startswith("SINK:PDO ") for command in self.transport.commands))
        self.transport.remove_device.emit()
        self.wait(lambda: page.pdo_list.count() == 0 and not page.refresh.isEnabled())

    def test_sink_pps_request_waits_for_ps_rdy_and_matching_readback(self):
        page = self._read_sink_dialog()
        transport = self.transport

        def packet(stamp, header, *words):
            return capture_wire(replace(synthetic_message(header, words), start_timestamp_us=stamp,
                                        end_timestamp_us=stamp + 50))

        def accepted(parameters):
            transport.request_status = f"ACCEPTED,{parameters}"
            transport.sink_state = "PE_SNK_TRANSITION_SINK"
            rdo = (2 << 28) | (1 << 24) | (252 << 9) | 10
            transport.queue.extend((packet(900, 0x1082, rdo), packet(1100, 0x0183),
                                    packet(1200, 0x1282, rdo), packet(1300, 0x0383)))

        transport.on_sink_request = accepted
        self.ws.device.start_capture.emit()
        self.wait(lambda: self.ws.device.state.capture == "running")
        page.pdo_list.setCurrentRow(1)
        page.voltage.setValue(5.041)
        self.assertFalse(page.request_button.isEnabled())
        page.voltage.setValue(5.040)
        page.current.setValue(0.5)
        with patch.object(QMessageBox, "question", return_value=QMessageBox.StandardButton.Cancel):
            page.request_button.click()
        self.assertNotIn("SINK:PDO 1,5040,500", transport.commands)
        with patch.object(QMessageBox, "question", return_value=QMessageBox.StandardButton.Yes):
            page.request_button.click()
        self.wait(lambda: "等待供电就绪" in page.request_result.text())
        self.assertFalse(self.ws._mode_actions["OBSERVER"].isEnabled())
        self.assertTrue(self.ws._sink_requesting)
        self.assertIn("协商值 FIXED · 5 V · 3 A", page.status.text())
        self.wait(lambda: "Request #3 / Accept #4" in page.request_result.text())
        transport.sink_state = "PE_SNK_READY"
        self.wait(lambda: "SINK:STATUS:CURRENT?" in transport.commands[transport.commands.index("SINK:PDO 1,5040,500"):])
        self.assertNotIn("协商完成", page.request_result.text())
        transport.contract = ("SPR_PPS,5,11,5", 5040, 500)
        transport.queue.append(packet(1400, 0x0586))
        self.wait(lambda: "协商完成" in page.request_result.text() and "PS_RDY #5" in page.request_result.text())
        self.assertIn("协商值 SPR_PPS · 5.04 V · 0.5 A", page.status.text())
        self.assertEqual(transport.commands.count("SINK:PDO 1,5040,500"), 1)
        destination = self.directory / "sink-request.json"
        with patch.object(QFileDialog, "getSaveFileName", return_value=(str(destination), "JSON")):
            page.save_result.click()
        report = json.loads(destination.read_text(encoding="utf-8"))
        self.assertEqual(report["request"]["voltage_mv"], 5040)
        self.assertTrue(report["capture_session"])
        self.assertEqual(report["frames"], [["Request", 3], ["Accept", 4], ["PS_RDY", 5]])

    def test_sink_fixed_rejection_and_existing_identical_contract(self):
        page = self._read_sink_dialog()
        transport = self.transport
        page.pdo_list.setCurrentRow(0)
        self.assertTrue(page.voltage.isReadOnly())
        page.current.setValue(3.0)
        with patch.object(QMessageBox, "question", return_value=QMessageBox.StandardButton.Yes):
            page.request_button.click()
            self.wait(lambda: "当前已是" in page.request_result.text())
            self.assertNotIn("SINK:PDO 0,5000,3000", transport.commands)
            transport.on_sink_request = lambda params: setattr(transport, "request_status", f"REJECTED,{params}")
            page.current.setValue(0.5)
            page.request_button.click()
            self.wait(lambda: "源端拒绝" in page.request_result.text())
        self.assertIn("SINK:PDO 0,5000,500", transport.commands)
        self.assertIn("最近请求 REJECTED", page.status.text())

    def test_sink_rejects_avs_band_overcurrent_and_pdo_changes_before_write(self):
        page = self._read_sink_dialog()
        transport = self.transport
        page.pdo_list.setCurrentRow(3)
        page.voltage.setValue(15.1)
        page.current.setValue(4)
        self.assertFalse(page.request_button.isEnabled())
        self.assertIn("–3 A", page.current_range.text())
        self.ws.device.request_sink_pdo.emit(SinkRequest(page._selected_pdo(), 15100, 4000))
        self.wait(lambda: "超出" in page.request_result.text())
        transport.source_pdos = (*transport.source_pdos[:3], "SPR_AVS,9,20,5,2")
        page.current.setValue(2)
        with patch.object(QMessageBox, "question", return_value=QMessageBox.StandardButton.Yes):
            page.request_button.click()
        self.wait(lambda: "源端档位已变化" in page.request_result.text())
        self.assertFalse(any(command.startswith("SINK:PDO ") for command in transport.commands))

    def test_sink_times_out_with_stale_request_status(self):
        page = self._read_sink_dialog()
        page.pdo_list.setCurrentRow(0)
        page.current.setValue(0.5)
        with (patch.object(QMessageBox, "question", return_value=QMessageBox.StandardButton.Yes),
              patch("electronic_load_gui.services.sink_capabilities._REQUEST_TIMEOUT_S", 0.25)):
            page.request_button.click()
            self.wait(lambda: "等待协商完成超时" in page.request_result.text())
        self.assertEqual(self.transport.commands.count("SINK:PDO 0,5000,500"), 1)
        self.assertIn("协商值 FIXED · 5 V · 3 A", page.status.text())
        self.assertTrue(self.ws._mode_actions["OBSERVER"].isEnabled())

    def test_deferred_trigger_service_in_isolation(self):
        transport = SimulatedDrpdTransport(self.window, ())
        protocol = DrpdProtocolClient(transport, self.window)
        trigger = TriggerService(protocol, lambda: True, self.window)
        observed = []
        trigger.changed.connect(observed.append)
        transport.open("COM99")
        trigger.activate("1.0.0-beta.1")
        self.wait(lambda: observed[-1].config is not None)
        self.assertEqual(observed[-1].config.threshold, 1)
        self.assertEqual(trigger.metadata()["event"], "OFF")
        transport.close()

    def test_replay_step_filter_locate_and_restore_selection(self):
        self.window.workspace_manager.select(1)
        self.ws.open_capture(FIXTURES / "usb_pd_m7_cuktech10mini_real.json")
        self.wait(lambda: self.ws._replay.state == "ready")
        self.ws.step.click()
        self.wait(lambda: self.ws.replay_model.rowCount() == 1)
        self.assertEqual(self.ws._replay.state, "paused")
        self.ws.speed.setCurrentIndex(self.ws.speed.count() - 1)
        self.ws.play.click()
        self.wait(lambda: self.ws._replay.state == "ended" and self.ws.replay_model.rowCount() == 48)
        frames = {event.index: event for event in self.ws.replay_model.rows}
        self.assertEqual([pdo.supply_type for pdo in frames[3].message.pdos], ["fixed"] * 5 + ["pps"] * 2)
        self.assertEqual([frames[i].message_name for i in (7, 9, 13, 17, 19, 21)],
                         ["Accept", "PS_RDY", "Source_Capabilities_Extended", "Status",
                          "Get_Manufacturer_Info", "Not_Supported"])
        self.assertEqual(frames[25].message.data_objects, (0x31180000,))
        self.assertEqual(frames[29].message.data_objects, (0x80787878,))
        self.assertEqual(frames[33].message.vdm.vdos[0].decoded_fields["usb_vid"], 0x2B01)
        self.assertEqual(frames[37].message.vdm.discovered_svids, (0x2717,))
        self.assertEqual((frames[41].message.vdm.svid, frames[41].message.vdm.vdos[0].raw), (0xFF01, 0x405))
        self.assertIn("vdm_discovery_response_mismatch", [issue.code for issue in frames[41].diagnostics])
        self.ws.keyword.setText("0x1144B12C")
        self.ws._find_first()
        selected = self.ws.table.currentIndex().data(CaptureTableModel.EventRole)
        self.assertEqual(selected.power.rdo.operating_current_ma, 3000)
        self.window.workspace_manager.select(0)
        self.window.workspace_manager.select(1)
        self.assertEqual(self.ws.table.currentIndex().data(CaptureTableModel.EventRole), selected)
        self.ws._page_actions[PdPage.DIAGNOSTICS].trigger()
        self.ws.keyword.setText("invalid_unchunked_header")
        self.ws._find_first()
        event = self.ws.table.currentIndex().data(CaptureTableModel.EventRole)
        self.assertEqual(event.message_name, "Security_Request")
        self.assertIsNone(event.extended.message)
        self.assertIn("88 A8 04 00", self.ws.details.raw.toPlainText())
        self.assertEqual(self.ws.replay_model.rowCount(), 48)
        self.ws.stop_replay.click()
        self.wait(lambda: self.ws._replay.state == "ready" and self.ws.replay_model.rowCount() == 0)

    def test_play_large_native_file_with_bounded_view_and_responsive_main_loop(self):
        path = self.directory / "large.drpd"
        _, wire, _ = synthetic_mixed_wire()
        record = next(parse_wire(wire))
        journal = CaptureJournal(path, {"capture_cycle_ns": 10.0})
        for _ in range(12000):
            journal.append(record, "synthetic")
        journal.close()
        self.window.workspace_manager.select(1)
        self.ws.open_capture(path)
        self.wait(lambda: self.ws._replay.state == "ready")
        replies = []
        heartbeat = QTimer(interval=20)
        heartbeat.timeout.connect(lambda: replies.append(monotonic()))
        heartbeat.start()
        self.ws.play.click()
        self.wait(lambda: self.ws._replay.state == "ended", limit=12)
        heartbeat.stop()
        self.assertGreaterEqual(len(replies), 3)
        self.assertEqual(self.ws._replay.count, 12000)
        self.assertLessEqual(self.ws.replay_model.rowCount(), 4000)
        self.assertEqual(self.ws.replay_model.hidden + self.ws.replay_model.rowCount(), 12000)

    def test_replay_pause_invalid_file_and_synthetic_epr_detail(self):
        self.window.workspace_manager.select(1)
        self.ws.open_capture(FIXTURES / "usb_pd_m7_cuktech10mini_real.json")
        self.wait(lambda: self.ws._replay.state == "ready")
        self.ws.play.click()
        self.wait(lambda: self.ws._replay.state == "playing")
        self.ws.pause.click()
        self.wait(lambda: self.ws._replay.state == "paused")
        count = self.ws.replay_model.rowCount()
        self.wait(lambda: self.ws._replay.count == count)
        self.assertLess(count, 48)
        malformed = self.directory / "malformed.drpd"
        malformed.write_text('{"format":"electronic-load-drpd-capture","version":900}\n', encoding="utf-8")
        self.ws.open_capture(malformed)
        self.wait(lambda: self.ws._replay.state == "error")
        self.assertEqual(self.ws.replay_model.rowCount(), 0)

        path = self.directory / "synthetic.drpd"
        _, wire, _ = synthetic_mixed_wire()
        journal = CaptureJournal(path, {"capture_cycle_ns": 10.0})
        for record in parse_wire(wire):
            journal.append(record, "synthetic")
        journal.close()
        self.ws.open_capture(path)
        self.wait(lambda: self.ws._replay.state == "ready")
        self.ws.speed.setCurrentIndex(self.ws.speed.count() - 1)
        self.ws.play.click()
        self.wait(lambda: self.ws._replay.state == "ended" and self.ws.replay_model.rowCount() == 22)
        self.ws.keyword.setText("0x9048c055")
        self.ws._find_first()
        current = self.ws.table.currentIndex().data(CaptureTableModel.EventRole)
        self.assertEqual(current.provenance, "synthetic")
        self.assertTrue(current.epr_observed)
        self.assertEqual((current.epr_pdo_count, current.power.rdo.operating_current_ma), (2, 4250))
        headings = [self.ws.details.extended.topLevelItem(i).text(0)
                    for i in range(self.ws.details.extended.topLevelItemCount())]
        self.assertIn("EPR 请求能力上下文", headings)
