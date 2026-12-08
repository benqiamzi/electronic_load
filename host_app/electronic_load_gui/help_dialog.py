from PySide6.QtWidgets import QDialog, QDialogButtonBox, QTextBrowser, QVBoxLayout


class HelpDialog(QDialog):
    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.setWindowTitle("使用帮助")
        self.resize(650, 500)
        layout = QVBoxLayout(self)
        guide = QTextBrowser()
        guide.setAccessibleName("上位机操作指南")
        guide.setMarkdown("""
## 电子负载

1. 连接电子负载的 USB 接口。在工具栏刷新并选择串口，点击「连接」，查看实时读数和运行状态。
2. 在「负载控制」中选择输出环路并点击「安全切换」。输入总恒流，或用 `<`、`>` 选步进，再用 `+`、`−` 调节。点击「应用电流」后开启负载。
3. 使用顶部「保护」「风扇」「故障」查看设备状态和设置。修改保护阈值前先关闭负载，所需操作由设备固件支持情况决定。
4. 从「曲线工具」开始或停止记录测量 CSV。从「通信日志」保存当前显示的串口收发记录。

## USB PD 测试

1. 从窗口左上角选择「USB PD 测试」。通过「设备 → 设备连接」连接 DRPD，从「总览」查看读数、波形和捕获消息。
2. 点击「开始捕获」记录报文。双击消息查看详情，或从「分析」打开 PDO/RDO、VDM/VDO、Extended/EPR、诊断和 Timestrip。
3. 用「捕获 → 保存 / 导出」保存原始捕获、CSV 摘要、JSON 详情或诊断报告。从「文件」打开离线回放或历史日志。

## 综合测试

1. 在各自工作区连接电子负载和 DRPD，再切到「综合测试」。填写可选的会话名称，点击「开始记录」等待 DRPD 确认开始捕获。
2. 点击「结束记录」后等待排空和归档。可在联合波形上点选 PD 事件，电子负载控制仍通过原工作区操作。
3. 从「历史会话」打开回放、定位原始帧，或导入导出 `.itest-session`。中断的会话会保留已保存的记录和失败原因。

## 无设备演示

选择「设置 → 打开 USB PD 离线示例」。点击「继续」播放构造的供电协商报文，也可点击「单帧」逐条查看。选择 Request 查看它关联的源端 PDO，通过 CRC 筛选查看示例中的一条校验失败报文。可从「保存 / 导出」保存分析结果。
""")
        layout.addWidget(guide)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        buttons.button(QDialogButtonBox.StandardButton.Close).setText("关闭")
        buttons.rejected.connect(self.close)
        layout.addWidget(buttons)
