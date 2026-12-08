from dataclasses import dataclass
from hashlib import sha256
import json
from math import isfinite
from pathlib import Path
import re

from .integrated_test_store import json_text
from .sink_capabilities import SinkRequest, SourcePDO


ACTION_LABELS = {"read_contract": "读回固定 PD 合约", "source_capabilities": "核对源能力报文",
                 "measure": "检查稳定采样", "set_current": "设置恒流", "set_input": "切换负载输入",
                 "spr_sweep": "逐档协商并测量空载 VBUS"}
SPR_LOAD_SETTLE_S = 0.25


def spr_requests(pdos: tuple[SourcePDO, ...]) -> tuple[list[SinkRequest], list[SourcePDO]]:
    """Use up to 500 mA of contract current for an unloaded 20 V SPR sweep."""
    targets, skipped = [], []
    for pdo in pdos:
        if pdo.kind not in ("FIXED", "SPR_PPS") or pdo.request_steps is None or pdo.minimum_v > 20:
            skipped.append(pdo)
            continue
        voltage_step, current_step = pdo.request_steps
        low = round(pdo.minimum_v * 1000)
        high = min(20_000, round(pdo.maximum_v * 1000))
        if voltage_step:
            low = (low + voltage_step - 1) // voltage_step * voltage_step
            high = high // voltage_step * voltage_step
            mid = (low + high) // (2 * voltage_step) * voltage_step
            voltages = tuple(dict.fromkeys((low, mid, high))) if low <= high else ()
        else:
            voltages = (low,)
        for voltage in voltages:
            current = min(500, pdo.current_limit_ma(voltage)) // current_step * current_step
            if current:
                request = SinkRequest(pdo, voltage, current)
                request.validate()
                targets.append(request)
        if not targets or targets[-1].pdo != pdo:
            skipped.append(pdo)
    return targets, skipped


def _check(condition, error: str) -> None:
    if not condition:
        raise ValueError(error)


def _number(value, label, low, high):
    _check(type(value) in (int, float) and low <= value <= high and isfinite(value), f"{label}超出范围")
    return float(value)


def _fields(value, expected, label):
    _check(isinstance(value, dict) and value.keys() == set(expected), f"{label}字段无效")


def _unique_fields(pairs):
    result = dict(pairs)
    _check(len(result) == len(pairs), "方案包含重复字段")
    return result


@dataclass(frozen=True, slots=True)
class AutomationStep:
    id: str
    action: str
    timeout_s: float
    parameters: dict


@dataclass(frozen=True, slots=True)
class AutomationPlan:
    name: str
    mode: str
    load_model: str
    drpd_model: str
    contract: dict
    limits: dict
    steps: tuple[AutomationStep, ...]
    canonical: str

    @property
    def digest(self) -> str:
        return sha256(self.canonical.encode("utf-8")).hexdigest()

    @property
    def uses_load(self) -> bool:
        return self.mode in ("cc", "spr_cc")

    @property
    def sweeps_spr(self) -> bool:
        return self.mode in ("spr_no_load", "spr_cc")

    def spr_load_points(self, request: SinkRequest) -> tuple[float, ...]:
        if self.mode != "spr_cc" or request.voltage_mv != 5000:
            return ()
        return tuple(amps for amps in self.steps[-1].parameters["load_points_a"]
                     if round(amps * 10000) <= request.current_ma * 10)

    def fits_low_power_bench(self) -> bool:
        return (self.contract["voltage_v"] == 5
                and self.limits["voltage_v"] <= 5.5 and self.limits["current_a"] <= 0.2
                and self.limits["power_w"] <= 1 and self.limits["max_on_s"] <= 6
                and self.limits["max_age_s"] <= 1.5 and self.limits["off_current_a"] <= 0.05
                and all(0.05 <= step.parameters["amps"] <= 0.1
                        for step in self.steps if step.action == "set_current")
                and all(step.parameters["current_tolerance_a"] <= 0.04
                        and step.parameters["voltage_tolerance_v"] <= 0.3
                        for step in self.steps if step.action == "measure"))

    @classmethod
    def load(cls, path: Path):
        with path.open("rb") as file:
            data = file.read(64 * 1024 + 1)
        _check(len(data) <= 64 * 1024, "方案文件超过 64 KiB")
        return cls.parse(json.loads(data, object_pairs_hook=_unique_fields))

    @classmethod
    def parse(cls, spec):
        _fields(spec, ("version", "name", "mode", "devices", "contract", "limits", "steps"), "方案")
        _check(type(spec["version"]) is int and spec["version"] == 1, "方案版本不受支持")
        name, mode = spec["name"], spec["mode"]
        _check(isinstance(name, str) and 1 <= len(name.strip()) <= 80 and name.isprintable(), "方案名称无效")
        _check(mode in ("no_load", "cc", "spr_no_load", "spr_cc"), "方案模式不受支持")
        devices = spec["devices"]
        _fields(devices, ("load_model", "drpd_model"), "设备")
        _check(all(isinstance(value, str) and 1 <= len(value) <= 40 and value.isprintable()
                   for value in devices.values()), "设备型号无效")
        contract = spec["contract"]
        _fields(contract, ("voltage_v", "minimum_current_a"), "固定合约")
        _check(type(contract["voltage_v"]) in (int, float) and contract["voltage_v"] in (5, 9), "首版仅支持固定 5 V 或 9 V")
        _number(contract["minimum_current_a"], "合约电流下限", 0.01, 5)
        limits = spec["limits"]
        _fields(limits, ("voltage_v", "current_a", "power_w", "off_current_a", "max_on_s", "max_age_s"), "限制")
        for key, low, high in (("voltage_v", 1, 36), ("current_a", 0.01, 6.5), ("power_w", 0.01, 110),
                               ("off_current_a", 0.001, 0.1), ("max_on_s", 0, 120), ("max_age_s", 0.2, 10)):
            _number(limits[key], key, low, high)
        _check(limits["off_current_a"] <= limits["current_a"] and limits["voltage_v"] >= contract["voltage_v"],
               "测量限制与合约不匹配")
        if mode in ("spr_no_load", "spr_cc"):
            _check(contract["voltage_v"] == 5 and limits["voltage_v"] <= 21 and limits["off_current_a"] <= 0.05,
                   "SPR 测试须从固定 5 V 空载开始")
        if mode == "spr_no_load":
            _check(limits["max_on_s"] == 0, "SPR 空载方案不允许开启输入")
        if mode == "spr_cc":
            _check(limits["current_a"] <= 0.2 and limits["power_w"] <= 1 and 0 < limits["max_on_s"] <= 6
                   and limits["max_age_s"] <= 1.5, "SPR 带载方案超过低功率台架限值")
        steps = cls._steps(spec["steps"], mode, contract, limits)
        return cls(name.strip(), mode, devices["load_model"], devices["drpd_model"], dict(contract), dict(limits),
                   steps, json_text(spec))

    @staticmethod
    def _steps(values, mode, contract, limits):
        _check(isinstance(values, list) and 3 <= len(values) <= 32, "方案步骤数须在 3 到 32 之间")
        steps, used = [], set()
        current, enabled = None, False
        measured_with_load = False
        for raw in values:
            _fields(raw, ("id", "action", "timeout_s", "parameters"), "步骤")
            identifier, action, params = raw["id"], raw["action"], raw["parameters"]
            _check(isinstance(identifier, str) and re.fullmatch(r"[A-Za-z0-9_-]{1,32}", identifier)
                   and identifier not in used, "步骤 ID 无效或重复")
            used.add(identifier)
            _check(isinstance(action, str) and action in ACTION_LABELS, "不支持的步骤")
            timeout = _number(raw["timeout_s"], "步骤超时", 0.2, 120)
            if action in ("read_contract", "source_capabilities"):
                _fields(params, (), action)
            elif action in ("measure", "spr_sweep"):
                fields = ("window_s", "samples", "voltage_tolerance_v", "current_tolerance_a")
                if action == "spr_sweep" and mode == "spr_cc":
                    fields += ("load_points_a", "load_current_tolerance_a")
                _fields(params, fields, action)
                _number(params["window_s"], "稳定窗口", 0.2, timeout)
                _number(params["voltage_tolerance_v"], "电压容差", 0.001, 1)
                _number(params["current_tolerance_a"], "电流容差", 0.001, limits["current_a"])
                _check(type(params["samples"]) is int and 2 <= params["samples"] <= 200, "有效样本数无效")
                if action == "spr_sweep" and mode == "spr_cc":
                    load_points = params["load_points_a"]
                    _check(isinstance(load_points, list) and 1 <= len(load_points) <= 4, "须配置 1 至 4 个恒流点")
                    ceiling = min(0.1, limits["current_a"], limits["power_w"] / 5.5)
                    for amps in load_points:
                        _number(amps, "恒流点", 0.05, ceiling)
                        _check(abs(amps * 10000 - round(amps * 10000)) < 1e-8, "恒流点须符合 0.1 mA 设置精度")
                    _check(load_points == sorted(set(load_points)), "恒流点须按电流递增且互不重复")
                    _number(params["load_current_tolerance_a"], "带载电流容差", 0.001, 0.025)
                    _check(params["window_s"] + SPR_LOAD_SETTLE_S < limits["max_on_s"], "稳定窗口及等待超过每点带载时限")
                if enabled:
                    _check(params["window_s"] < limits["max_on_s"], "稳定窗口超过批准的输出时间")
                    measured_with_load = True
            else:
                _check(mode == "cc", "空载方案不接受改变输出的步骤")
                if action == "set_current":
                    _fields(params, ("amps",), action)
                    _check(not enabled, "设流前须关闭输入")
                    current = _number(params["amps"], "设定电流", 0.001,
                                      min(limits["current_a"], contract["minimum_current_a"],
                                          limits["power_w"] / limits["voltage_v"]))
                else:
                    _fields(params, ("enabled",), action)
                    _check(type(params["enabled"]) is bool and params["enabled"] != enabled, "输入步骤无效或重复")
                    enabled = params["enabled"]
                    _check(not enabled or (current is not None and limits["max_on_s"] > 0), "启用前须设流并配置输出时限")
            steps.append(AutomationStep(identifier, action, timeout, dict(params)))
        actions = {step.action for step in steps}
        if mode in ("spr_no_load", "spr_cc"):
            _check([step.action for step in steps] == ["read_contract", "source_capabilities", "spr_sweep"],
                   "SPR 方案须依次读回合约、核对源能力和逐档协商")
            return tuple(steps)
        _check("spr_sweep" not in actions, "该方案模式不支持 SPR 逐档协商")
        _check(steps[0].action == "read_contract" and {"source_capabilities", "measure"} <= actions,
               "方案须先读回合约，并包含协议与测量验证")
        _check(mode != "cc" or (measured_with_load and not enabled), "带载方案须测量并关闭输入")
        return tuple(steps)
