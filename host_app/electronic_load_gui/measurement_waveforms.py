from collections import deque
from math import nan

import pyqtgraph as pg
from PySide6.QtWidgets import QComboBox, QHBoxLayout, QLabel, QVBoxLayout, QWidget

from .services.telemetry_service import AnalogSample


class MeasurementWaveforms(QWidget):
    """Display recent samples from the open DRPD connection."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self._samples: deque[tuple[AnalogSample, bool]] = deque(maxlen=601)
        self._origin_us: int | None = None
        self._gap = False

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        header = QHBoxLayout()
        header.addWidget(QLabel("实时波形"), 1)
        self.window = QComboBox()
        self.window.setAccessibleName("波形时间窗口")
        for seconds in (30, 60, 300):
            self.window.addItem(f"最近 {seconds} 秒", seconds)
        self.window.setCurrentIndex(1)
        self.window.currentIndexChanged.connect(self._redraw)
        header.addWidget(self.window)
        layout.addLayout(header)

        chart = pg.GraphicsLayoutWidget()
        chart.setBackground("#fbfcfe")
        chart.setAccessibleName("VBUS 电压、IBUS 电流和功率随设备时间变化")
        layout.addWidget(chart, 1)
        self._curves = []
        self._time_plot = chart.addPlot(row=0, col=0)
        self._time_plot.enableAutoRange(x=False)
        for row, label, unit, color in (
            (0, "VBUS", "V", "#2563a8"),
            (1, "IBUS", "A", "#087968"),
            (2, "功率", "W", "#a05419"),
        ):
            plot = self._time_plot if row == 0 else chart.addPlot(row=row, col=0)
            if row:
                plot.setXLink(self._time_plot)
            plot.setMouseEnabled(x=False, y=False)
            plot.setMenuEnabled(False)
            plot.getAxis("left").setWidth(68)
            plot.setLabel("left", label, units=unit)
            plot.showGrid(x=True, y=True, alpha=0.25)
            if row < 2:
                plot.hideAxis("bottom")
            else:
                plot.setLabel("bottom", "相对设备时间", units="s")
            self._curves.append(plot.plot(pen=pg.mkPen(color, width=2), symbol="o", symbolSize=3,
                                          symbolPen=None, symbolBrush=color))
        self._redraw()

    def add_sample(self, sample: AnalogSample) -> None:
        if self._samples:
            previous, _ = self._samples[-1]
            delta = sample.timestamp_us - previous.timestamp_us
            if delta == 0:
                return
            if delta < 0:
                self.clear()
            elif delta > 1_500_000:
                self._gap = True
        if self._origin_us is None:
            self._origin_us = sample.timestamp_us
        self._samples.append((sample, self._gap))
        self._gap = False
        if self.isVisible():
            self._redraw()

    def break_line(self) -> None:
        self._gap = True

    def clear(self) -> None:
        self._samples.clear()
        self._origin_us = None
        self._gap = False
        self._redraw()

    def showEvent(self, event):
        super().showEvent(event)
        self._redraw()

    def _redraw(self):
        seconds = self.window.currentData()
        right = 0.0
        times, voltages, currents, powers = [], [], [], []
        if self._samples:
            right = (self._samples[-1][0].timestamp_us - self._origin_us) / 1e6
            for sample, gap in self._samples:
                time = (sample.timestamp_us - self._origin_us) / 1e6
                if time < right - seconds:
                    continue
                if gap and times:
                    times.append(time)
                    voltages.append(nan)
                    currents.append(nan)
                    powers.append(nan)
                times.append(time)
                voltages.append(sample.voltage)
                currents.append(sample.current)
                powers.append(sample.voltage * sample.current)
        for curve, values in zip(self._curves, (voltages, currents, powers), strict=True):
            curve.setData(times, values, connect="finite")
        self._time_plot.setXRange(max(0, right - seconds), max(right, seconds), padding=0)
