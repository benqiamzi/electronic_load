from dataclasses import dataclass
import re
from secrets import token_hex
from time import monotonic

from PySide6.QtCore import QObject, QTimer, Signal

from .telemetry_service import unsigned


INQUIRY_LABELS = {
    "GET_SOURCE_CAP": "读取源能力",
    "GET_SOURCE_CAP_EXTENDED": "读取扩展源能力",
    "GET_STATUS": "读取源端状态…",
    "GET_SOURCE_INFO": "读取源端信息",
    "GET_PPS_STATUS": "读取 PPS 状态",
    "GET_REVISION": "读取协议版本",
    "GET_MANUFACTURER_INFO": "读取制造商信息…",
    "GET_COUNTRY_CODES": "读取国家／地区代码",
    "GET_COUNTRY_INFO": "读取国家／地区信息…",
    "GET_BATTERY_CAP": "读取电池能力…",
    "GET_BATTERY_STATUS": "读取电池状态…",
    "DISCOVER_IDENTITY": "发现设备标识",
    "DISCOVER_SVIDS": "发现 SVID",
    "DISCOVER_MODES": "发现模式…",
    "GET_DIGESTS": "读取证书摘要",
    "GET_CERTIFICATE": "读取证书片段…",
    "CHALLENGE": "发送认证质询…",
}
AUTH_INQUIRIES = ("GET_DIGESTS", "GET_CERTIFICATE", "CHALLENGE")
_BATTERY_INQUIRIES = ("GET_BATTERY_CAP", "GET_BATTERY_STATUS")
_OUTCOMES = {
    "RESPONSE": "已收到源端响应", "NOT_SUPPORTED": "源端不支持此查询", "REJECTED": "源端拒绝了查询",
    "WAIT": "源端要求等待", "GOODCRC_TIMEOUT": "等待 GoodCRC 超时", "RESPONSE_TIMEOUT": "等待源端响应超时",
    "PROTOCOL_ERROR": "协议错误", "MALFORMED_RESPONSE": "源端响应格式无效", "RESPONSE_TOO_LARGE": "源端响应超长",
    "ABORTED": "查询已中止", "NAK": "源端返回 VDM NAK", "BUSY": "源端返回 VDM Busy",
}
_PAYLOAD_OUTCOMES = ("RESPONSE", "NAK", "BUSY")
_WRITE_KEY = "source-inquiry"
_TIMEOUT_S = 4


def _in_range(value, lower, upper):
    return type(value) is int and lower <= value <= upper


@dataclass(frozen=True, slots=True)
class InquiryRequest:
    token: str
    arguments: tuple[str | int, ...] = ()

    def command(self):
        token, args = self.token, self.arguments
        if token not in INQUIRY_LABELS:
            raise ValueError("此源端查询类型不可用")
        if token == "GET_MANUFACTURER_INFO":
            valid = args == ("PORT",) or (len(args) == 2 and args[0] == "BATTERY" and _in_range(args[1], 0, 7))
        elif token == "GET_COUNTRY_INFO":
            valid = len(args) == 1 and isinstance(args[0], str) and re.fullmatch(r"[A-Z]{2}", args[0])
        elif token in _BATTERY_INQUIRIES:
            valid = len(args) == 1 and _in_range(args[0], 0, 7)
        elif token == "DISCOVER_MODES":
            valid = len(args) == 1 and _in_range(args[0], 1, 65535)
        elif token == "GET_CERTIFICATE":
            valid = (len(args) == 3 and _in_range(args[0], 0, 7) and _in_range(args[1], 0, 4095)
                     and _in_range(args[2], 1, 256) and args[1] + args[2] <= 4096)
        elif token == "CHALLENGE":
            valid = len(args) == 1 and _in_range(args[0], 0, 7)
            if valid:
                args = (*args, token_hex(32).upper())
        else:
            valid = not args
        if not valid:
            raise ValueError("查询参数无效，请检查目标、编号或范围")
        fields = (f'"{value}"' if isinstance(value, str) else str(value) for value in args)
        return "SINK:INQ " + ",".join((token, *fields))


@dataclass(frozen=True, slots=True)
class InquiryStatus:
    outcome: str
    request_id: int
    token: str
    response_class: int
    response_type: int
    response_length: int

    @classmethod
    def parse(cls, line):
        outcome, request_id, token, response_class, response_type, length = line.split(",")
        if outcome not in _OUTCOMES and outcome not in ("NONE", "PENDING"):
            raise ValueError("固件返回了未知查询状态")
        status = cls(outcome, unsigned(request_id, 32), token, unsigned(response_class, 8),
                     unsigned(response_type, 8), unsigned(length, 16))
        if status.response_length > 260:
            raise ValueError("固件返回的查询响应长度超出上限")
        return status


@dataclass(frozen=True, slots=True)
class InquiryResult:
    request: InquiryRequest | None = None
    message: str = ""
    busy: bool = False
    status: InquiryStatus | None = None
    payload: bytes | None = None
    capture_session: str = ""
    started_us: int | None = None
    received_us: int | None = None


class SourceInquiry(QObject):
    """Send one firmware-supported SOP inquiry and correlate its result by firmware request ID."""

    changed = Signal(object)

    def __init__(self, protocol, parent):
        super().__init__(parent)
        self._protocol = protocol
        self._generation = 0
        self.busy = False

    def clear(self):
        self._generation += 1
        self._protocol.cancel_queued(_WRITE_KEY)
        self.busy = False
        self.changed.emit(InquiryResult())

    def send(self, request: InquiryRequest, capture_session="", completed=None):
        if self.busy:
            return
        try:
            command = request.command()
        except ValueError as error:
            self.changed.emit(InquiryResult(request, str(error)))
            return
        self.busy = True
        generation = self._generation
        baseline_id = 0
        deadline = 0.0
        started_us = None
        self.changed.emit(InquiryResult(request, "正在核对 SINK 协商状态…", busy=True))

        def finish(message, status=None, payload=None, received_us=None):
            if generation == self._generation:
                self.busy = False
                result = InquiryResult(request, message, status=status, payload=payload,
                                       capture_session=capture_session, started_us=started_us, received_us=received_us)
                self.changed.emit(result)
                if completed is not None:
                    completed(result)

        def query(command, received, errback=None):
            if generation == self._generation:
                def active(line):
                    if generation == self._generation:
                        received(line)

                self._protocol.query_text(command, active, errback=errback or (lambda error: finish(str(error))))

        def ready(line):
            if line not in ("PE_SNK_READY", "PE_SNK_EPR_KEEPALIVE"):
                finish(f"等待 SINK 完成供电协商后重试 · {line}")
            elif request.token == "GET_PPS_STATUS":
                query("SINK:STATUS:PDO?", check_pps)
            else:
                read_baseline()

        def check_pps(line):
            if line.split(",", 1)[0] == "SPR_PPS":
                read_baseline()
            else:
                finish("读取 PPS 状态需要当前供电档位为 SPR PPS")

        def read_baseline():
            query("SINK:INQ:STAT?", checked_baseline)

        def checked_baseline(line):
            nonlocal baseline_id
            status = InquiryStatus.parse(line)
            if status.outcome == "PENDING":
                finish("设备有一笔源端查询正在进行")
                return
            baseline_id = status.request_id
            query("SYST:ERR?", check_errors_before_write)

        def check_errors_before_write(line):
            if not line.startswith("0,"):
                finish(f"查询尚未发送 · DRPD 报告既有 SCPI 错误 {line}")
                return
            query("SYST:TIMESTAMP?", send_with_timestamp)

        def send_with_timestamp(line):
            nonlocal started_us
            started_us = unsigned(line, 64)
            self._protocol.command(command, callback=written, errback=lambda error: finish(str(error)), key=_WRITE_KEY)

        def written():
            nonlocal deadline
            if generation != self._generation:
                return
            deadline = monotonic() + _TIMEOUT_S
            self.changed.emit(InquiryResult(request, "查询已提交，等待读回源端响应…", busy=True))
            query("SYST:ERR?", check_errors_after_write)

        def check_errors_after_write(line):
            if line.startswith("0,"):
                poll()
            else:
                finish(f"DRPD 未接受该查询 · {line}")

        def poll():
            if generation != self._generation:
                return
            if monotonic() >= deadline:
                finish("等待查询结果超时")
            else:
                query("SINK:INQ:STAT?", received_status)

        def received_status(line):
            status = InquiryStatus.parse(line)
            if status.request_id == baseline_id:
                QTimer.singleShot(60, self, poll)
            elif status.token != request.token or status.outcome == "NONE":
                finish("固件返回了另一笔查询的状态")
            elif status.outcome == "PENDING":
                QTimer.singleShot(60, self, poll)
            elif status.outcome in _PAYLOAD_OUTCOMES and status.response_length:
                self._protocol.query_binary("SINK:INQ:RESP?", lambda body: read_payload(status, body),
                                            errback=lambda error: finish(f"响应读取失败 · {error}", status))
            else:
                complete(_OUTCOMES[status.outcome], status)

        def read_payload(status, body):
            if len(body) != status.response_length:
                finish("响应长度与固件状态不一致", status)
                return

            def confirm(line):
                if InquiryStatus.parse(line) != status:
                    finish("读取响应期间设备的查询结果已变化")
                    return
                message = _OUTCOMES[status.outcome]
                if status.outcome == "RESPONSE" and request.token in AUTH_INQUIRIES:
                    message = "源端返回认证错误" if body[1:2] == b"\x7f" else "已收到认证报文，可查看原始内容"
                complete(message, status, body)

            query("SINK:INQ:STAT?", confirm)

        def complete(message, status, payload=None):
            query("SYST:TIMESTAMP?", lambda line: finish(message, status, payload, unsigned(line, 64)),
                  errback=lambda _: finish(message, status, payload))

        query("SINK:STATUS?", ready)
