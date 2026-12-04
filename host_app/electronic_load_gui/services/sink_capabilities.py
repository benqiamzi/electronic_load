from dataclasses import dataclass, replace
from time import monotonic

from PySide6.QtCore import QObject, QTimer, Signal

from ..protocols.usb_pd.diagnostics import ParseStatus
from ..protocols.usb_pd.models import PDODirection, PDOInfo, SupplyType
from ..protocols.usb_pd.rdo import decode_rdo
from .telemetry_service import number, unsigned

SINK_FIRMWARE = "1.0.0-beta.1"
_REQUEST_STEPS = {"FIXED": (0, 10), "SPR_PPS": (20, 50), "SPR_AVS": (100, 50)}
_SUPPLY_TYPES = {"FIXED": SupplyType.FIXED, "SPR_PPS": SupplyType.PPS, "SPR_AVS": SupplyType.SPR_AVS}
_REQUEST_TIMEOUT_S = 5
_REQUEST_WRITE_KEY = "sink-pdo-request"
_REQUEST_FAILURES = {
    "REJECTED": "源端拒绝了请求", "WAIT": "源端要求等待", "NOT_SUPPORTED": "源端不支持该请求",
    "TIMEOUT": "固件等待源端响应超时",
}


@dataclass(frozen=True, slots=True)
class SourcePDO:
    position: int
    kind: str
    minimum_v: float
    maximum_v: float
    current_a: float | None = None
    power_w: float | None = None
    high_range_current_a: float | None = None

    @classmethod
    def parse(cls, position: int, response: str) -> "SourcePDO":
        kind, *fields = response.removesuffix(",").split(",")
        length = {"FIXED": 2, "VARIABLE": 3, "BATTERY": 3, "SPR_PPS": 3, "SPR_AVS": 4, "EPR_AVS": 3}
        if len(fields) != length.get(kind):
            raise ValueError(f"PDO {position} 类型或字段不可用：{kind}")
        values = [number(field) for field in fields]
        if min(values) < 0 or (kind != "FIXED" and values[0] > values[1]):
            raise ValueError(f"PDO {position} 的电压或范围无效")
        if kind == "FIXED":
            return cls(position, kind, values[0], values[0], current_a=values[1])
        if kind in ("BATTERY", "EPR_AVS"):
            return cls(position, kind, values[0], values[1], power_w=values[2])
        return cls(position, kind, values[0], values[1], current_a=values[2],
                   high_range_current_a=values[3] if kind == "SPR_AVS" else None)

    @property
    def request_steps(self) -> tuple[int, int] | None:
        voltage_limit = {"FIXED": 20, "SPR_PPS": 21, "SPR_AVS": 20}.get(self.kind, 0)
        if 1 <= self.position <= 7 and 0 < self.minimum_v <= self.maximum_v <= voltage_limit:
            return _REQUEST_STEPS.get(self.kind)
        return None

    def current_limit_ma(self, voltage_mv: int) -> int:
        current = self.current_a
        if self.kind == "SPR_AVS" and voltage_mv > 15000:
            current = self.high_range_current_a
        return round((current or 0) * 1000)


@dataclass(frozen=True, slots=True)
class SinkRequest:
    pdo: SourcePDO
    voltage_mv: int
    current_ma: int

    @property
    def parameters(self) -> tuple[int, int, int]:
        return self.pdo.position - 1, self.voltage_mv, self.current_ma

    def validate(self):
        steps = self.pdo.request_steps
        if steps is None:
            raise ValueError("该档位不支持手动请求")
        voltage_step, current_step = steps
        if not round(self.pdo.minimum_v * 1000) <= self.voltage_mv <= round(self.pdo.maximum_v * 1000):
            raise ValueError("请求电压超出档位范围")
        if voltage_step and self.voltage_mv % voltage_step:
            raise ValueError(f"请求电压须为 {voltage_step} mV 的整数倍")
        if not current_step <= self.current_ma <= self.pdo.current_limit_ma(self.voltage_mv):
            raise ValueError("请求电流超出该电压的档位范围")
        if self.current_ma % current_step:
            raise ValueError(f"请求电流须为 {current_step} mA 的整数倍")

    def matches_frame(self, message) -> bool:
        if message.header.spec_revision not in (1, 2) or len(message.data_objects) != 1:
            return False
        pdo = self.pdo
        capability = PDOInfo(
            0, pdo.position, PDODirection.SOURCE, _SUPPLY_TYPES[pdo.kind],
            voltage_min_mv=round(pdo.minimum_v * 1000), voltage_max_mv=round(pdo.maximum_v * 1000),
            current_max_ma=pdo.current_limit_ma(self.voltage_mv),
            current_max_15v_ma=pdo.current_limit_ma(15000), current_max_20v_ma=pdo.current_limit_ma(20000),
        )
        rdo = decode_rdo(message.data_objects[0], capability, revision=message.header.spec_revision)
        return (rdo.status == ParseStatus.VALID and rdo.operating_current_ma == self.current_ma
                and (pdo.kind == "FIXED" or rdo.operating_voltage_mv == self.voltage_mv))


@dataclass(frozen=True, slots=True)
class SinkAttempt:
    request: SinkRequest
    capture_session: str = ""
    device_timestamp_us: int | None = None
    sent: bool = False
    result: str = ""
    frames: tuple[tuple[str, int], ...] = ()


@dataclass(frozen=True, slots=True)
class SinkSnapshot:
    pdos: tuple[SourcePDO, ...] = ()
    negotiated_type: str = ""
    negotiated_mv: float | None = None
    negotiated_ma: float | None = None
    request_status: str = ""
    sink_error: int | None = None
    busy: bool = False
    error: str = ""
    requesting: bool = False
    request_message: str = ""
    attempt: SinkAttempt | None = None


class SinkCapabilities(QObject):
    """Read Source PDOs and verify manual Sink contracts through the SCPI queue."""

    changed = Signal(object)

    def __init__(self, protocol, parent=None):
        super().__init__(parent)
        self._protocol = protocol
        self._generation = 0
        self._snapshot = SinkSnapshot()
        self._trace_interrupted = False

    @property
    def requesting(self) -> bool:
        return self._snapshot.requesting

    def _emit(self, snapshot):
        self._snapshot = snapshot
        self.changed.emit(snapshot)

    def clear(self):
        self._generation += 1
        self._protocol.cancel_queued(_REQUEST_WRITE_KEY)
        self._emit(SinkSnapshot())

    def refresh(self):
        if self._snapshot.busy:
            return
        generation = self._generation
        self._emit(SinkSnapshot(busy=True, attempt=self._snapshot.attempt,
                                request_message=self._snapshot.attempt.result if self._snapshot.attempt else ""))
        pdos = []
        status = {}

        def finish(snapshot):
            if generation == self._generation:
                self._emit(replace(snapshot, attempt=self._snapshot.attempt, request_message=self._snapshot.request_message))

        def failed(error):
            finish(SinkSnapshot(error=str(error)))

        def query(command, received):
            if generation == self._generation:
                self._protocol.query_text(command, received, errback=failed)

        def read_pdo(count):
            if len(pdos) == count:
                read_status(iter((
                    ("SINK:STATUS:PDO?", "negotiated_type", lambda line: line.split(",", 1)[0]),
                    ("SINK:STATUS:VOLTAGE?", "negotiated_mv", number),
                    ("SINK:STATUS:CURRENT?", "negotiated_ma", number),
                    ("SINK:REQUEST:STATUS?", "request_status", lambda line: self._request_state(line)[0]),
                    ("SINK:STATUS:ERROR?", "sink_error", lambda line: unsigned(line, 32)),
                )))
                return
            index = len(pdos)

            def received(line):
                pdos.append(SourcePDO.parse(index + 1, line))
                read_pdo(count)

            query(f"SINK:PDO? {index}", received)

        def read_status(queries):
            item = next(queries, None)
            if item is None:
                finish(SinkSnapshot(tuple(pdos), **status))
                return
            command, key, parse = item

            def received(line):
                status[key] = parse(line)
                read_status(queries)

            query(command, received)

        def counted(line):
            count = unsigned(line, 32)
            if count > 16:
                raise ValueError("Source PDO 数量超出设备范围")
            read_pdo(count)

        def ready(line):
            if line not in ("PE_SNK_READY", "PE_SNK_EPR_KEEPALIVE"):
                failed(f"当前 Sink 状态：{line}")
                return
            query("SINK:PDO:COUNT?", counted)

        query("SINK:STATUS?", ready)

    def request(self, request: SinkRequest, capture_session=""):
        if self._snapshot.busy:
            return
        try:
            if request.pdo not in self._snapshot.pdos:
                raise ValueError("请重新读取 Source PDO 并选择档位")
            request.validate()
        except ValueError as error:
            self._emit(replace(self._snapshot, request_message=str(error), attempt=None))
            return

        generation = self._generation
        parameters = request.parameters
        baseline = None
        deadline = 0.0
        self._trace_interrupted = False
        self._emit(replace(self._snapshot, busy=True, requesting=True, request_message="正在核对当前档位…",
                           attempt=SinkAttempt(request, capture_session)))

        def finish(message, **changes):
            if generation == self._generation:
                attempt = replace(self._snapshot.attempt, result=message)
                self._emit(replace(self._snapshot, busy=False, requesting=False, request_message=message,
                                   attempt=attempt, **changes))

        def failed(error):
            lead = "未能确认协商结果" if deadline else "请求未发出"
            finish(f"{lead} · {error}")

        def query(command, received):
            if generation == self._generation:
                self._protocol.query_text(command, received, errback=failed)

        def contract_matches(voltage, current):
            return (voltage, current) == parameters[1:]

        def check_ready(line):
            if line != "PE_SNK_READY":
                failed(f"手动档位请求要求 SINK 处于 SPR 就绪状态，当前为 {line}")
                return
            query(f"SINK:PDO? {parameters[0]}", check_pdo)

        def check_pdo(line):
            if SourcePDO.parse(request.pdo.position, line) != request.pdo:
                failed("源端档位已变化，请重新读取 Source PDO")
                return
            query("SINK:REQUEST:STATUS?", check_baseline)

        def check_baseline(line):
            nonlocal baseline
            baseline = self._request_state(line)
            if baseline[0] == "PENDING":
                failed("设备仍在处理上一次请求")
            elif baseline == ("ACCEPTED", parameters):
                self._read_contract(query, check_existing)
            else:
                query("SYST:ERR?", send)

        def check_existing(kind, voltage, current):
            if kind == request.pdo.kind and contract_matches(voltage, current):
                finish("当前已是所选供电档位", negotiated_type=kind, negotiated_mv=voltage,
                       negotiated_ma=current, request_status="ACCEPTED")
            else:
                query("SYST:ERR?", send)

        def send(line):
            if not line.startswith("0,"):
                failed(f"DRPD 已报告 SCPI 错误：{line}")
                return
            if capture_session:
                query("SYST:TIMESTAMP?", lambda stamp: write(unsigned(stamp, 64)))
            else:
                write()

        def write(timestamp_us=None):
            if generation != self._generation:
                return
            self._snapshot = replace(self._snapshot, attempt=replace(self._snapshot.attempt,
                                                                     device_timestamp_us=timestamp_us))
            self._protocol.command("SINK:PDO " + ",".join(map(str, parameters)), callback=written,
                                   errback=failed, key=_REQUEST_WRITE_KEY)

        def written():
            nonlocal deadline
            if generation != self._generation:
                return
            deadline = monotonic() + _REQUEST_TIMEOUT_S
            self._emit(replace(self._snapshot, request_message="请求已发送，等待源端协商…",
                               attempt=replace(self._snapshot.attempt, sent=True)))
            query("SYST:ERR?", check_error)

        def check_error(line):
            if line.startswith("0,"):
                poll()
            else:
                finish(f"DRPD 未执行该请求 · {line}")

        def poll():
            query("SINK:REQUEST:STATUS?", check_outcome)

        def wait_for_contract():
            if monotonic() >= deadline:
                finish("等待协商完成超时，请读取当前 PDO 和实际 VBUS")
            else:
                QTimer.singleShot(100, self, poll)

        def check_outcome(line):
            nonlocal baseline
            outcome = self._request_state(line)
            state, received_parameters = outcome
            if received_parameters != parameters or outcome == baseline:
                if outcome != baseline:
                    baseline = None
                wait_for_contract()
            elif state in _REQUEST_FAILURES:
                finish(_REQUEST_FAILURES[state], request_status=state)
            elif state == "ACCEPTED":
                query("SINK:STATUS?", check_completion)
            else:
                baseline = None
                wait_for_contract()

        def check_completion(line):
            if line == "PE_SNK_READY":
                self._read_contract(query, check_contract)
            else:
                self._emit(replace(self._snapshot, request_message="源端已接受，等待供电就绪…"))
                wait_for_contract()

        def check_contract(kind, voltage, current):
            if kind == request.pdo.kind and contract_matches(voltage, current):
                finish(f"协商完成 · 档位 {request.pdo.position} · {voltage / 1000:g} V · {current / 1000:g} A",
                       negotiated_type=kind, negotiated_mv=voltage, negotiated_ma=current, request_status="ACCEPTED")
            else:
                wait_for_contract()

        query("SINK:STATUS?", check_ready)

    def observe(self, event):
        attempt = self._snapshot.attempt
        if (attempt is None or self._trace_interrupted or not attempt.sent or attempt.device_timestamp_us is None
                or event.session_id != attempt.capture_session or event.sop != "SOP" or event.message is None
                or event.crc == "invalid" or event.record.decode_result
                or not 0 <= event.timestamp_us - attempt.device_timestamp_us <= _REQUEST_TIMEOUT_S * 1_000_000):
            return
        frames = attempt.frames
        last = frames[-1][0] if frames else ""
        name = event.message_name
        if not frames:
            if name != "Request" or event.sender != "Sink" or not attempt.request.matches_frame(event.message):
                return
        elif name == "Request" and event.sender == "Sink":
            if last == "Accept" or not attempt.request.matches_frame(event.message):
                self._trace_interrupted = True
            return
        elif event.sender != "Source" or name not in {
            "Request": ("Accept", "Reject", "Wait", "Not_Supported"), "Accept": ("PS_RDY",),
        }.get(last, ()):
            return
        self._emit(replace(self._snapshot, attempt=replace(attempt, frames=(*frames, (name, event.session_index)))))

    @staticmethod
    def _read_contract(query, received):
        def read_voltage(pdo):
            kind = pdo.split(",", 1)[0]
            query("SINK:STATUS:VOLTAGE?", lambda voltage: read_current(kind, number(voltage)))

        def read_current(kind, voltage):
            query("SINK:STATUS:CURRENT?", lambda current: received(kind, voltage, number(current)))

        query("SINK:STATUS:PDO?", read_voltage)

    @staticmethod
    def _request_state(line):
        state, index, voltage, current = line.split(",")
        if state not in ("NONE", "PENDING", "ACCEPTED") and state not in _REQUEST_FAILURES:
            raise ValueError("最近 Sink 请求状态无效")
        return state, tuple(unsigned(value, 32) for value in (index, voltage, current))
