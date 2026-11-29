from dataclasses import dataclass

from ..protocols.usb_pd.diagnostics import ParseDiagnostic
from ..protocols.usb_pd.models import PDOInfo, VDMInfo
from ..protocols.usb_pd.pdo import decode_pdo
from ..protocols.usb_pd.vdm import decode_vdm
from .source_inquiry import AUTH_INQUIRIES, INQUIRY_LABELS, InquiryResult


_RESPONSE_TYPES = {
    "GET_SOURCE_CAP": (2, 1, "Source_Capabilities", 4, 28),
    "GET_SOURCE_CAP_EXTENDED": (0, 1, "Source_Capabilities_Extended", 24, 25),
    "GET_STATUS": (0, 2, "Status", 6, 7),
    "GET_SOURCE_INFO": (2, 11, "Source_Info", 4, 4),
    "GET_PPS_STATUS": (0, 12, "PPS_Status", 4, 4),
    "GET_REVISION": (2, 12, "Revision", 4, 4),
    "GET_MANUFACTURER_INFO": (0, 7, "Manufacturer_Info", 5, 26),
    "GET_COUNTRY_CODES": (0, 14, "Country_Codes", 4, 26),
    "GET_COUNTRY_INFO": (0, 13, "Country_Info", 4, 26),
    "GET_BATTERY_CAP": (0, 5, "Battery_Capabilities", 9, 9),
    "GET_BATTERY_STATUS": (2, 5, "Battery_Status", 4, 4),
    **dict.fromkeys(("DISCOVER_IDENTITY", "DISCOVER_SVIDS", "DISCOVER_MODES"), (2, 15, "Vendor_Defined", 4, 28)),
    **dict.fromkeys(AUTH_INQUIRIES, (0, 9, "Security_Response", 4, 260)),
}
_CONTROL_RESULTS = {"NOT_SUPPORTED": "Not_Supported", "REJECTED": "Reject", "WAIT": "Wait"}


@dataclass(frozen=True, slots=True)
class InquiryReadback:
    result: InquiryResult
    name: str
    summary: str
    fields: tuple[tuple[str, object], ...] = ()
    pdos: tuple[PDOInfo, ...] = ()
    vdm: VDMInfo | None = None
    diagnostics: tuple[ParseDiagnostic, ...] = ()

    @property
    def payload(self) -> bytes:
        return self.result.payload or b""

    @property
    def correlatable(self) -> bool:
        result = self.result
        return (bool(result.capture_session) and result.started_us is not None and result.received_us is not None
                and (bool(self.payload) or result.status.outcome in _CONTROL_RESULTS))

    def matches(self, event) -> bool:
        start, end = self.result.started_us, self.result.received_us
        if (event.session_id != self.result.capture_session or not self.correlatable
                or not start <= event.timestamp_us <= end
                or event.sender != "Source" or event.sop != "SOP" or event.crc == "invalid"
                or event.message_name != self.name or event.inquiry is not None):
            return False
        if not self.payload:
            return self.result.status.outcome in _CONTROL_RESULTS
        if self.result.status.response_class == 0:
            message = event.extended.message if event.extended is not None else None
            return message is not None and message.status == "complete" and message.payload == self.payload
        return event.message.body == self.payload


def decode_readback(result: InquiryResult) -> InquiryReadback:
    status = result.status
    token = result.request.token
    name = _CONTROL_RESULTS.get(status.outcome, _RESPONSE_TYPES[token][2])
    if not result.payload:
        return InquiryReadback(result, name, result.message)

    category, response_type, _, low, high = _RESPONSE_TYPES[token]
    body = result.payload
    try:
        if (status.response_class, status.response_type) != (category, response_type) or not low <= len(body) <= high:
            raise ValueError("消息类型或载荷长度与查询不匹配")
        if token == "GET_SOURCE_CAP":
            pdos = tuple(decode_pdo(word, direction="source", index=index) for index, word in enumerate(_words(body), 1))
            fixed = [f"{pdo.voltage_max_mv / 1000:g} V / {pdo.current_max_ma / 1000:g} A"
                     for pdo in pdos if pdo.supply_type == "fixed"]
            summary = " · ".join((f"{len(pdos)} 个 PDO", *fixed[:2]))
            return InquiryReadback(result, name, summary, pdos=pdos)
        if name == "Vendor_Defined":
            vdm = decode_vdm(_words(body))
            fields = (("SVID", f"0x{vdm.svid:04X}"), ("命令", vdm.command_name or vdm.command))
            summary = f"{vdm.command_name or INQUIRY_LABELS[token]} · 0x{vdm.svid:04X} · {status.outcome}"
            return InquiryReadback(result, name, summary, fields, vdm=vdm, diagnostics=vdm.diagnostics)
        values = _fields(token, body)
        summary = " · ".join(f"{key} {value}" for key, value in values[:3])
        return InquiryReadback(result, name, summary, values)
    except ValueError as error:
        issue = ParseDiagnostic("inquiry", "inquiry_response_format", str(error))
        return InquiryReadback(result, name, "回读载荷格式无效", diagnostics=(issue,))


def _words(body):
    if len(body) % 4:
        raise ValueError("载荷长度不是 4 字节的整数倍")
    return tuple(int.from_bytes(body[i:i + 4], "little") for i in range(0, len(body), 4))


def _fields(token, body):
    def u16(offset):
        return int.from_bytes(body[offset:offset + 2], "little")

    def hex16(offset):
        return f"0x{u16(offset):04X}"

    def capacity(offset):
        value = u16(offset)
        return "未知" if value == 0xFFFF else "未安装" if value == 0 else f"{value / 10:g} Wh"

    if token == "GET_REVISION":
        return (("PD 修订版", f"{body[3] >> 4}.{body[3] & 15}"), ("PD 版本", f"{body[2] >> 4}.{body[2] & 15}"))
    if token == "GET_SOURCE_INFO":
        return (("最大功率", f"{body[2]} W"), ("当前功率上限", f"{body[1]} W"), ("报告功率", f"{body[0]} W"))
    if token == "GET_PPS_STATUS":
        voltage = "未知" if u16(0) == 0xFFFF else f"{u16(0) / 50:g} V"
        current = "未知" if body[2] == 0xFF else f"{body[2] / 20:g} A"
        return (("输出电压", voltage), ("输出电流", current), ("限流", "是" if body[3] & 8 else "否"),
                ("状态标志", f"0x{body[3]:02X}"))
    if token == "GET_STATUS":
        temperature = f"{body[0]} °C" if body[0] >= 2 else "低于 2 °C" if body[0] == 1 else "未报告"
        events = [label for bit, label in ((1, "过流"), (2, "过温"), (3, "过压"), (4, "限流")) if body[3] & (1 << bit)]
        return (("内部温度", temperature), ("事件", "、".join(events) or "无"), ("电源状态", f"0x{body[5]:02X}"))
    if token == "GET_SOURCE_CAP_EXTENDED":
        pdp = (("EPR 功率", f"{body[24]} W"),) if len(body) > 24 else ()
        return (("VID", hex16(0)), ("PID", hex16(2)), ("SPR 功率", f"{body[23] & 127} W"), *pdp,
                ("固件版本字段", body[8]), ("硬件版本字段", body[9]))
    if token == "GET_MANUFACTURER_INFO":
        manufacturer = body[4:].partition(b"\x00")[0].decode("ascii")
        return (("制造商", manufacturer), ("VID", hex16(0)), ("PID", hex16(2)))
    if token == "GET_COUNTRY_CODES":
        if len(body) != 2 + 2 * body[0]:
            raise ValueError("国家／地区代码数与载荷长度不匹配")
        codes = ", ".join(body[i:i + 2].decode("ascii") for i in range(2, len(body), 2))
        return (("国家／地区", codes),)
    if token == "GET_COUNTRY_INFO":
        return (("国家／地区", body[:2].decode("ascii")), ("地区数据", body[4:].hex(" ").upper()))
    if token == "GET_BATTERY_CAP":
        return (("设计容量", capacity(4)), ("最近满充容量", capacity(6)), ("电池编号无效", bool(body[8] & 1)),
                ("VID", hex16(0)), ("PID", hex16(2)))
    if token == "GET_BATTERY_STATUS":
        present = bool(body[1] & 2)
        raw_capacity = u16(2)
        charge = "未知" if raw_capacity == 0xFFFF else f"{raw_capacity / 10:g} Wh" if present else "未安装"
        return (("当前容量", charge),
                ("电池已安装", present), ("状态", ("充电", "放电", "空闲", "保留")[(body[1] >> 2) & 3]),
                ("电池编号无效", bool(body[1] & 1)))
    if body[1] == 0x7F:
        return (("认证错误", f"0x{body[2]:02X}"), ("错误数据", f"0x{body[3]:02X}"))
    if token == "GET_DIGESTS":
        slots = ", ".join(str(slot) for slot in range(8) if body[3] & (1 << slot)) or "无"
        return (("证书槽位", slots), ("摘要载荷", f"{len(body) - 4} B"))
    return (("证书槽位", body[2]), ("认证载荷", f"{len(body) - 4} B"))
