from importlib.resources import files
import json
from pathlib import Path

from PySide6.QtCore import Qt, QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import QDialog, QFileDialog, QHBoxLayout, QLabel, QPushButton, QVBoxLayout

from .services.automation_plan import ACTION_LABELS, AutomationPlan


class AutomationDialog(QDialog):
    def __init__(self, runner, parent=None, *, available):
        super().__init__(parent)
        self.runner, self.available = runner, available
        self.plan = None
        self.setWindowTitle("综合自动测试")
        self.resize(510, 290)
        layout = QVBoxLayout(self)
        self.plan_label, self.status, self.output = QLabel(), QLabel(), QLabel()
        for label in (self.plan_label, self.status, self.output):
            label.setWordWrap(True)
            label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        select = QHBoxLayout()
        self.template_button = QPushButton("固定 5 V 空载")
        self.cc_button = QPushButton("固定 5 V / 100 mA")
        self.spr_button = QPushButton("SPR 空载逐档")
        self.spr_cc_button = QPushButton("SPR 5 V 分级带载")
        self.file_button = QPushButton("选择 JSON 方案…")
        select.addWidget(self.template_button)
        select.addWidget(self.cc_button)
        select.addWidget(self.file_button)
        layout.addLayout(select)
        spr_templates = QHBoxLayout()
        spr_templates.addWidget(self.spr_button)
        spr_templates.addWidget(self.spr_cc_button)
        layout.addLayout(spr_templates)
        layout.addWidget(self.plan_label)
        layout.addWidget(self.status)
        layout.addWidget(self.output)
        actions = QHBoxLayout()
        self.start_button = QPushButton("确认台架并开始")
        self.cancel_button = QPushButton("停止测试")
        self.report_button = QPushButton("打开报告目录")
        for button in (self.start_button, self.cancel_button, self.report_button):
            actions.addWidget(button)
        layout.addLayout(actions)
        self.template_button.clicked.connect(self.load_template)
        self.cc_button.clicked.connect(self.load_low_power_template)
        self.spr_button.clicked.connect(self.load_spr_template)
        self.spr_cc_button.clicked.connect(self.load_spr_cc_template)
        self.file_button.clicked.connect(self._select_plan)
        self.start_button.clicked.connect(self._start)
        self.cancel_button.clicked.connect(runner.cancel)
        self.report_button.clicked.connect(self._open_reports)
        runner.changed.connect(self.refresh)
        self.load_template()

    def load_template(self):
        self._load_example("fixed-5v-no-load.json")

    def load_low_power_template(self):
        self._load_example("fixed-5v-cc-bench.json")

    def load_spr_template(self):
        self._load_example("spr-no-load.json")

    def load_spr_cc_template(self):
        self._load_example("spr-5v-cc.json")

    def _load_example(self, name):
        resource = files("electronic_load_gui").joinpath("examples", name)
        try:
            self.set_plan(AutomationPlan.parse(json.loads(resource.read_text(encoding="utf-8"))))
        except (OSError, ValueError) as exc:
            self.plan = None
            self.plan_label.setText(str(exc))
            self.refresh()

    def set_plan(self, plan):
        self.plan = plan
        steps = " → ".join(ACTION_LABELS[step.action] for step in plan.steps)
        voltage, current = plan.contract["voltage_v"], plan.contract["minimum_current_a"]
        availability = {
            "no_load": "空载测试将保持电子负载输入关闭。",
            "cc": "实机带载须有本地失联关断。低功率台架测试期间请保持在场。",
            "spr_no_load": "保持负载关闭，关闭 DRPD 的 EPR 进入选项，逐档请求至 20 V，完成后返回固定 5 V。",
            "spr_cc": "仅在 5 V 点执行已配置的恒流测试。其他点测量空载 VBUS。换档前确认输入关闭。",
        }
        self.plan_label.setText(f"{plan.name}\n起始固定 {voltage:g} V，合约至少 {current:g} A\n"
                                f"{steps}\n{availability[plan.mode]}")
        self.refresh()

    def _select_plan(self):
        path, _ = QFileDialog.getOpenFileName(self, "选择自动测试方案", "", "JSON (*.json)")
        if path:
            try:
                self.set_plan(AutomationPlan.load(Path(path)))
            except (OSError, ValueError) as exc:
                self.plan = None
                self.plan_label.setText(f"方案校验失败，{exc}")
                self.refresh()

    def _start(self):
        if self.plan and self.available():
            self.runner.start(self.plan)

    def _open_reports(self):
        path = self.runner.report_path
        directory = path.parent if path else self.runner.capture.store_path.parent / "automation_reports"
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(directory)))

    def refresh(self):
        runner = self.runner
        self.template_button.setEnabled(not runner.active)
        self.cc_button.setEnabled(not runner.active)
        self.spr_button.setEnabled(not runner.active)
        self.spr_cc_button.setEnabled(not runner.active)
        self.file_button.setEnabled(not runner.active)
        self.start_button.setEnabled(self.plan is not None and runner.can_start and self.available())
        self.cancel_button.setEnabled(runner.can_cancel)
        self.report_button.setEnabled(not runner.active and (runner.capture.store_path.parent / "automation_reports").is_dir())
        self.status.setText(" · ".join(filter(None, (runner.status, runner.reason))))
        self.output.setText(str(runner.report_path.with_suffix(".md")) if runner.report_path
                            else runner.report_error)
