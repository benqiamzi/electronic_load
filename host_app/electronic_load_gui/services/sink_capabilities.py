from dataclasses import dataclass

from PySide6.QtCore import QObject, Signal

from .telemetry_service import number, unsigned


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


class SinkCapabilities(QObject):
    """Read the source PDO list and existing contract through the device's SCPI queue."""

    changed = Signal(object)

    def __init__(self, protocol, parent=None):
        super().__init__(parent)
        self._protocol = protocol
        self._generation = 0
        self._busy = False

    def clear(self):
        self._generation += 1
        self._busy = False
        self.changed.emit(SinkSnapshot())

    def refresh(self):
        if self._busy:
            return
        self._busy = True
        generation = self._generation
        self.changed.emit(SinkSnapshot(busy=True))
        pdos = []
        status = {}

        def finish(snapshot):
            if generation == self._generation:
                self._busy = False
                self.changed.emit(snapshot)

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
                    ("SINK:REQUEST:STATUS?", "request_status", self._request_state),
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

    @staticmethod
    def _request_state(line):
        state, index, voltage, current = line.split(",")
        if state not in ("NONE", "PENDING", "ACCEPTED", "REJECTED", "WAIT", "NOT_SUPPORTED", "TIMEOUT"):
            raise ValueError("最近 Sink 请求状态无效")
        for value in (index, voltage, current):
            unsigned(value, 32)
        return state
