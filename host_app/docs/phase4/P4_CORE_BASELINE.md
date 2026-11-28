# V1.1 核心功能开发基线

2026-11-28 从 `feature/usb-pd-gui` 的 `ff0cbe1ab04a9cf63af8a61dd4a4502d99d922bf` 创建 `codex/p4-core-completion`。基线开始时 Git 跟踪文件无修改，V1.1 计划与本地测试产物尚未跟踪。

| 组件 | 验证版本 |
| --- | --- |
| Python | 3.13.2，Windows x64 |
| PySide6 | 6.12.0 |
| pyqtgraph | 0.14.0 |
| NumPy | 2.5.5 |

基线在 `host_app` 目录使用 `QT_QPA_PLATFORM=offscreen` 执行 `python -m unittest discover -s tests -q`，170 项通过。

运行 `python run.py` 后，切到 USB PD 工作区并选择 DRPD CDC 串口，在实时捕获页启停并保存 `.drpd`。离线回放可直接打开已有原始捕获，支持逐帧和继续。捕获与回放页均提供原始文件、CSV、JSON 和诊断报告导出。参见 [上位机说明](../../README.md)。
