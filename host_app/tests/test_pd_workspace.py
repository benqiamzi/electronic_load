from collections import deque
import csv
from math import isnan
from pathlib import Path
from tempfile import TemporaryDirectory, mkstemp
from time import monotonic
import unittest
from unittest.mock import patch

from PySide6.QtCore import QEventLoop, QObject, QSettings, QThread, QTimer, Qt, Signal, Slot
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from electronic_load_gui.devices.drpd.capture_client import CaptureClient
from electronic_load_gui.devices.drpd.protocol_client import DrpdProtocolClient
from electronic_load_gui.main_window import MainWindow
from electronic_load_gui.services.capture_file import CaptureJournal, CaptureReader
from electronic_load_gui.services.analysis_service import AnalysisService
from electronic_load_gui.services.log_service import Annotation, LogService
from electronic_load_gui.services.session_package import SessionPackage
from electronic_load_gui.services.telemetry_service import AnalogSample
from electronic_load_gui.services.trigger_service import TriggerService
from electronic_load_gui.pd_views import CaptureTableModel
from protocol_m7_fixtures import parse_wire, synthetic_mixed_wire
from test_usb_pd import FIXTURES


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
                     "BUS:CC:CAP:EN?": "ON" if self.enabled else "OFF", "SINK:STATUS?": "PE_SNK_READY",
                     "SINK:EPR:EN?": "ON", "SINK:CAP:EPR:COUNT?": "0", "BUS:CC:CAP:COUNT?": str(len(self.queue)),
                     "MEAS:ALL?": "4974734490,5.11,0.00,1.72,0.01,0.01,0.01,2.95,0.01,1.63,4974731430,6,34",
                     "BUS:CC:ROLE?": f"{self.role},ATTACHED,DUT,CC1,USDS,CC1", "BUS:VBUS:STAT?": "ENABLED,NONE,NONE",
                     "BUS:VBUS:OVPT?": "48", "BUS:VBUS:OCPT?": "5", "SINK:STATUS:ERROR?": "0",
                     "TRIG:STAT?": "IDLE", "TRIG:EV:COUNT?": "0", "TRIG:EV:TYPE?": "OFF",
                     "TRIG:EV:THRESH?": "1", "TRIG:EV:SEND?": "ANY", "TRIG:EV:MSGTYPE:FILT?": "",
                     "TRIG:EV:AUTOREPEAT?": "OFF", "TRIG:SYNC:MODE?": "PULSE_HIGH", "TRIG:SYNC:PULSE?": "1000",
                     "SINK:PDO:COUNT?": "3", "SINK:PDO? 0": "FIXED,5,3,", "SINK:PDO? 1": "SPR_PPS,5,11,5,",
                     "SINK:PDO? 2": "EPR_AVS,15,28,140", "SINK:STATUS:PDO?": "FIXED,5,3",
                     "SINK:STATUS:VOLTAGE?": "5000", "SINK:STATUS:CURRENT?": "3000",
                     "SINK:REQUEST:STATUS?": "ACCEPTED,0,5000,3000"}
        if command in responses:
            response = (responses[command] + "\n").encode("ascii")
        elif command == "BUS:CC:CAP:DATA?":
            response = self.queue.popleft() if self.queue else b"-200\n"
        else:
            if command == "BUS:CC:CAP:EN ON":
                self.enabled = True
            elif command == "BUS:CC:CAP:EN OFF":
                self.enabled = False
            elif command.startswith("BUS:CC:ROLE "):
                self.role = command.split()[-1]
            elif command == "SINK:INQ GET_SOURCE_CAP" and self.enabled:
                self.queue.extend(self.wires)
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

    def test_switch_retains_running_capture_and_independent_port_ownership(self):
        self.assertEqual(self.window.workspace_stack.currentIndex(), 0)
        self.window.workspace_manager.select(1)
        self.ws.connect_button.click()
        self.wait(lambda: self.ws.device.state.connection == "connected" and self.ws.device.state.epr_config == "ON")
        self.assertIsNot(self.transport.thread(), QThread.currentThread())
        self.ws.navigation.setCurrentRow(1)
        self.ws.go.click()
        self.wait(lambda: self.ws.device.state.capture == "running")
        self.ws.query.click()
        self.window.workspace_manager.select(0)
        for _ in range(6):
            self.window.workspace_manager.select(1)
            self.window.workspace_manager.select(0)
        self.wait(lambda: self.ws.live_model.rowCount() == 48)
        self.assertIn("采集中", self.window.pd_status.text())
        self.assertEqual(self.transport.opens, 1)
        self.window.port_combo.addItem("COM99", "COM99")
        self.window.port_combo.setCurrentIndex(self.window.port_combo.findData("COM99"))
        self.window.connect_button.click()
        self.assertFalse(self.window.device.transport.is_open)
        self.assertIn("正由 USB PD", self.window.connection_error_text.toPlainText())
        self.window.workspace_manager.select(1)
        self.assertEqual(self.ws.navigation.currentRow(), 1)
        self.ws.halt.click()
        self.wait(lambda: self.ws.device.state.capture == "idle" and self.ws.device.state.device_capture is False)
        metrics = self.ws.device.state.metrics
        self.assertEqual((metrics.received, metrics.analyzed, metrics.archived), (48, 48, 48))
        self.assertEqual((metrics.pending, metrics.peak_pending), (0, 8))
        self.assertGreater(metrics.analysis_ns, 0)
        self.assertEqual(metrics.crc_unavailable, sum(e.crc == "unavailable" for e in self.ws.live_model.rows))
        self.ws.clear_display.click()
        self.assertEqual(self.ws.live_model.rowCount(), 0)
        destination = self.directory / "live.drpd"
        self.ws.export_capture("live", "raw", destination)
        self.wait(lambda: destination.exists() and not self.ws._exporting)
        with CaptureReader(destination) as reader:
            self.assertEqual(len(tuple(reader)), 48)
            self.assertNotIn("trigger", reader.metadata)
        self.assertFalse(any(command.startswith("TRIG:") for command in self.transport.commands))
        self.assertFalse(any(self.ws.navigation.item(i).text() == "Trigger"
                             for i in range(self.ws.navigation.count())))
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
        self.ws.navigation.setCurrentRow(4)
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
        self.assertEqual(restored.pd_workspace.navigation.currentRow(), 4)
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
        self.ws.connect_button.click()
        self.wait(lambda: self.ws._telemetry.sample is not None)
        self.assertEqual(self.ws._telemetry.sample.voltage, 5.11)
        self.assertEqual(self.ws.measurements._values["dut_cc1"].text(), "1.72 V")
        self.ws.navigation.setCurrentRow(1)
        stream = self.directory / "stream.csv"
        self.ws.device.start_stream.emit(stream)
        self.ws.go.click()
        self.wait(lambda: self.ws.device.state.capture == "running")
        self.ws.query.click()
        self.wait(lambda: self.ws.live_model.rowCount() == 48)
        self.ws.navigation.setCurrentRow(9)
        self.ws._select_timeline_frame(3)
        selected = self.ws._current_event()
        self.assertEqual(selected.index, 3)
        self.assertTrue(self.ws.timestrip._marker.isVisible())
        self.ws._annotate(selected, Annotation(True, "测试备注"))
        self.wait(lambda: self.ws.live_model.annotation(selected).flagged)
        self.ws.flag_filter.setCurrentIndex(1)
        self.ws._apply_filter()
        self.assertEqual(self.ws.filter.rowCount(), 1)
        self.ws.halt.click()
        self.wait(lambda: self.ws.device.state.capture == "idle" and not self.ws._stream_path)
        with stream.open(encoding="utf-8-sig", newline="") as file:
            self.assertEqual(len(list(csv.DictReader(file))), 48)
        self.ws.navigation.setCurrentRow(10)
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
        self.window.workspace_manager.select(1)
        self.ws.navigation.setCurrentRow(8)
        page = self.ws.measurements
        self.assertIs(self.ws.pages.currentWidget(), page)
        self.assertTrue(page.waveforms.isVisible())
        self.ws.device.connect_port("COM99")
        self.wait(lambda: self.ws._telemetry.sample is not None and len(page.waveforms._samples) == 1)
        self.assertEqual(self.ws.device.state.capture, "idle")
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

    def test_switching_to_observer_keeps_polling_and_passive_capture(self):
        self.ws.device.connect_port("COM99")
        self.wait(lambda: self.ws.device.state.sink_state == "PE_SNK_READY" and self.ws._telemetry.role is not None)
        self.ws.device.set_bus_role.emit("OBSERVER")
        self.wait(lambda: self.ws.device.state.role == "OBSERVER" and not self.ws.device.state.role_changing)
        self.assertEqual(self.ws._telemetry.role.role, "OBSERVER")
        self.assertEqual(self.ws._telemetry.protection.status, "ENABLED")
        self.assertEqual(self.ws.device.state.sink_state, "")
        self.ws.device.start_capture.emit()
        self.wait(lambda: self.ws.device.state.capture == "running")
        self.assertFalse(self.ws.query.isEnabled())
        self.ws.device.set_bus_role.emit("SINK")
        self.ws.device.stop_capture.emit()
        self.wait(lambda: self.ws.device.state.capture == "idle")
        commands = self.transport.commands
        after_switch = commands[commands.index("BUS:CC:ROLE OBSERVER") + 1:]
        self.assertIn("BUS:CC:ROLE?", after_switch)
        self.assertIn("BUS:VBUS:STAT?", after_switch)
        self.assertNotIn("BUS:CC:ROLE SINK", after_switch)
        self.assertFalse(any(command.startswith("SINK:") for command in after_switch))

    def test_read_only_sink_pdos_displays_contract_and_clears_after_disconnect(self):
        self.ws.navigation.setCurrentRow(11)
        self.ws.device.connect_port("COM99")
        page = self.ws.sink_pdos
        self.wait(page.refresh.isEnabled)
        page.refresh.click()
        self.wait(lambda: page.table.rowCount() == 3)
        self.assertEqual(page.table.item(0, 2).text(), "5")
        self.assertEqual(page.table.item(1, 3).text(), "11")
        self.assertEqual(page.table.item(2, 5).text(), "140")
        self.assertIn("协商值 FIXED · 5 V · 3 A", page.status.text())
        self.assertFalse(any(command.startswith("SINK:PDO ") for command in self.transport.commands))
        self.transport.remove_device.emit()
        self.wait(lambda: page.table.rowCount() == 0 and not page.refresh.isEnabled())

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
        self.ws.navigation.setCurrentRow(6)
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
