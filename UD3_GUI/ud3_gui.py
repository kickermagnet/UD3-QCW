"""UD3 control panel for a QCW Tesla coil. Run with run_gui.bat or "python ud3_gui.py"."""
import csv
import json
import sys
import threading
import time
from datetime import datetime
from pathlib import Path

import pyqtgraph as pg
from PySide6 import QtCore, QtGui, QtWidgets as W
from PySide6.QtCore import Qt, Signal
from serial.tools import list_ports

from ud3_flash import FlashError, flash, load_cyacd
from ui_analysis import AnalysisWindow
from ui_scope import ScopePanel
from ud3_link import SETTINGS, MAX_POINTS, START_LIT, START_LOST, START_MISSED, TICK_MS, UD3Error, UD3Link, ramp_from_breakpoints, switch_legacy_to_console

BUS_STATUS = ("off", "charging", "ready", "temp 1 fault", "temp 2 fault", "temp 3 fault", "battery high", "battery low")
MAX_MS = MAX_POINTS * TICK_MS
LOG_ROOT = Path.home() / "UD3_logs"
CONFIG_PATH = Path(__file__).with_name("ud3_config.json")
SIGNAL_LOST_S = 1.0     # telemetry comes 10 times a second

BG, PANEL, LINE, TEXT, DIM = "#14171c", "#1c2027", "#343b46", "#e4e8ee", "#8f9aa8"
BLUE, AMBER, RED, GREEN = "#5aa9ff", "#ffb340", "#e5383b", "#4cc38a"

STYLE = f"""
* {{ font-size: 13px; color: {TEXT}; }}
QMainWindow, QWidget {{ background: {BG}; }}
QDockWidget::title {{ background: {PANEL}; padding: 6px; }}
QMenu::item:selected, QMenuBar::item:selected {{ background: #353d49; }}
QGroupBox {{ background: {PANEL}; border: 1px solid {LINE}; border-radius: 6px; margin-top: 20px; padding: 8px; }}
QGroupBox::title {{ subcontrol-origin: margin; left: 2px; padding: 0 2px; color: {DIM}; background: {BG}; }}
QGroupBox QWidget {{ background: {PANEL}; }}
QPushButton {{ background: #2a303a; border: 1px solid {LINE}; border-radius: 4px; padding: 6px 12px; }}
QPushButton:hover {{ background: #353d49; }}
QPushButton:disabled, QLabel:disabled, QDoubleSpinBox:disabled, QSpinBox:disabled {{ color: #5b6470; }}
QPushButton:focus, QLineEdit:focus, QAbstractSpinBox:focus, QComboBox:focus {{ border: 1px solid {BLUE}; }}
QPushButton#estop {{ background: {RED}; border: none; font-size: 18px; font-weight: 700; color: white; padding: 12px 26px; }}
QPushButton#estop:hover {{ background: #ff4d50; }}
QPushButton#armed {{ background: {AMBER}; color: #14171c; font-weight: 700; }}
QCheckBox::indicator {{ width: 13px; height: 13px; border: 1px solid #5b6470; border-radius: 3px; background: #101318; }}
QCheckBox::indicator:checked {{ background: {BLUE}; border-color: {BLUE}; }}
QLineEdit, QAbstractSpinBox, QComboBox, QPlainTextEdit, QTableWidget {{ background: #101318; border: 1px solid {LINE}; border-radius: 4px; padding: 4px; }}
QHeaderView::section {{ background: {PANEL}; color: {DIM}; border: none; padding: 5px; }}
QTabWidget::pane {{ border: 1px solid {LINE}; }}
QTabBar::tab {{ background: {BG}; color: {DIM}; padding: 7px 16px; }}
QTabBar::tab:selected {{ color: {TEXT}; border-bottom: 2px solid {BLUE}; }}
"""


def load_config():
    try:
        config = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
        return config if isinstance(config, dict) else {}
    except (OSError, ValueError):
        return {}


def save_config(config):
    try:
        CONFIG_PATH.write_text(json.dumps(config, indent=1), encoding="utf-8")
    except OSError:
        pass


class RampPlot(pg.PlotWidget):
    """Breakpoint editor: drag points, double-click adds one, right-click removes one."""

    changed = Signal()

    def __init__(self):
        super().__init__(background="#101318")
        self.points = [[0.0, 10.0], [12.0, 80.0]]
        self._drag = None
        item = self.getPlotItem()
        item.setMenuEnabled(False)
        item.hideButtons()
        item.showGrid(x=True, y=True, alpha=0.18)
        item.setLabel("bottom", "Time (mS)")
        item.setLabel("left", "Drive (% of full scale)")
        item.vb.setMouseEnabled(False, False)
        self.curve = item.plot(pen=pg.mkPen(BLUE, width=2), fillLevel=0, brush=(90, 169, 255, 40))
        self.dots = pg.ScatterPlotItem(size=13, brush=BLUE, pen=pg.mkPen("#101318", width=2))
        item.addItem(self.dots)
        self.label = pg.TextItem(color=TEXT, anchor=(0.5, 1.5))
        item.addItem(self.label)
        self.label.hide()
        self.limit = pg.InfiniteLine(angle=90, pen=pg.mkPen(AMBER, style=Qt.DashLine), label="bus too low from here",
                                     labelOpts={"position": 0.08, "color": AMBER, "anchors": [(0, 1), (1, 1)]})
        item.addItem(self.limit)
        self.limit.hide()
        self.held = pg.InfiniteLine(angle=90, pen=pg.mkPen(GREEN, style=Qt.DashLine), label="current limit from here",
                                    labelOpts={"position": 0.16, "color": GREEN, "anchors": [(0, 1), (1, 1)]})
        item.addItem(self.held)
        self.held.hide()
        # the last pulse as the UD3 recorded it: the drive it really gave, and the primary current on its own axis
        self.given = item.plot(pen=pg.mkPen("#e8eaed", width=1.5, style=Qt.DotLine))
        self.amps_view = pg.ViewBox()
        self.amps_view.setMouseEnabled(False, False)
        self.amps_view.setAcceptedMouseButtons(Qt.NoButton)
        item.scene().addItem(self.amps_view)
        item.showAxis("right")
        item.getAxis("right").linkToView(self.amps_view)
        item.getAxis("right").setPen(GREEN)
        item.getAxis("right").setTextPen(GREEN)
        item.getAxis("right").setLabel("Primary current (A)", color=GREEN)
        self.amps_view.setXLink(item.vb)
        self.amps_curve = pg.PlotCurveItem(pen=pg.mkPen(GREEN, width=2))
        self.amps_view.addItem(self.amps_curve)
        self.amps_view.setYRange(0, 100, padding=0)
        item.vb.sigResized.connect(lambda: self.amps_view.setGeometry(item.vb.sceneBoundingRect()))
        self.amps_view.setZValue(-1)        # the breakpoints stay on top
        self.redraw()

    def show_pulse(self, amps, drive, start=0):
        """One value per tick each, empty lists to clear. A value is the average over the tick that starts at its time.
        start: ticks before the ramp began, these go to the left of 0."""
        xs = [(i + 0.5 - start) * TICK_MS for i in range(len(amps))]
        self.amps_curve.setData(xs, amps)
        self.given.setData([(i - start) * TICK_MS for i in range(len(drive))], drive)
        end = max(self.points[-1][0], 1)
        self.setXRange(min(-0.02 * end, -(start + 1) * TICK_MS if start else 0), 1.08 * end, padding=0)
        if amps:
            self.amps_view.setYRange(0, max(10, max(amps)) * 1.15, padding=0)

    def show_limit(self, ms):
        """Where the last pulse ran out of bus voltage, None = it didn't."""
        self.limit.setVisible(ms is not None)
        if ms is not None:
            self.limit.setValue(ms)

    def show_held(self, ms):
        """Where the soft current limit stepped in, None = it didn't."""
        self.held.setVisible(ms is not None)
        if ms is not None:
            self.held.setValue(ms)

    def set_points(self, points):
        self.points = [list(map(float, p)) for p in points]
        self.redraw()
        self.changed.emit()

    def redraw(self, rescale=True):
        xs, ys = zip(*self.points)
        self.curve.setData(xs, ys)
        self.dots.setData(xs, ys)
        if rescale:
            end = max(xs[-1], 1)
            self.setRange(xRange=(-0.02 * end, 1.08 * end), yRange=(0, 106), padding=0)

    def _to_data(self, event):
        p = self.getPlotItem().vb.mapSceneToView(self.mapToScene(event.position().toPoint()))
        return p.x(), p.y()

    def _nearest(self, event):
        vb = self.getPlotItem().vb
        pos = QtCore.QPointF(self.mapToScene(event.position().toPoint()))
        best, distance = None, 16
        for i, (x, y) in enumerate(self.points):
            d = QtCore.QLineF(pos, vb.mapViewToScene(QtCore.QPointF(x, y))).length()
            if d < distance:
                best, distance = i, d
        return best

    def mousePressEvent(self, event):
        i = self._nearest(event)
        if event.button() == Qt.LeftButton:
            self._drag = i
        elif event.button() == Qt.RightButton and i not in (None, 0) and len(self.points) > 2:
            del self.points[i]
            self.redraw()
            self.changed.emit()

    def mouseMoveEvent(self, event):
        i = self._drag
        if i is None:
            return
        x, y = self._to_data(event)
        low = 0 if i == 0 else self.points[i - 1][0] + TICK_MS
        high = 0 if i == 0 else (self.points[i + 1][0] - TICK_MS if i + 1 < len(self.points) else MAX_MS)
        self.points[i] = [round(min(max(x, low), high), 1), round(min(max(y, 0), 100), 1)]
        self.redraw(rescale=False)
        self.label.setText(f"{self.points[i][0]:.1f} mS, {self.points[i][1]:.0f}%")
        self.label.setPos(*self.points[i])
        self.label.show()
        self.changed.emit()

    def mouseReleaseEvent(self, event):
        if self._drag is not None:
            self._drag = None
            self.label.hide()
            self.redraw()

    def mouseDoubleClickEvent(self, event):
        x, y = self._to_data(event)
        if event.button() == Qt.LeftButton and self._nearest(event) is None and 0 < x <= MAX_MS:
            self.points.append([round(x, 1), round(min(max(y, 0), 100), 1)])
            self.points.sort()
            self.redraw()
            self.changed.emit()

    def wheelEvent(self, event):
        event.ignore()


class SessionLog:
    """One folder per connection: telemetry.csv, and shots.jsonl with everything needed to repeat a shot."""

    def __init__(self):
        self.folder = LOG_ROOT / datetime.now().strftime("%Y-%m-%d_%H-%M-%S")
        self.folder.mkdir(parents=True, exist_ok=True)
        self._file = open(self.folder / "telemetry.csv", "w", newline="")
        self._csv = None
        self.shots = 0

    def telemetry(self, t):
        row = {"time": datetime.now().isoformat(timespec="milliseconds"), **t}
        if self._csv is None:
            self._csv = csv.DictWriter(self._file, row)
            self._csv.writeheader()
        self._csv.writerow(row)

    def shot(self, record):
        self.shots += 1
        record = {"shot": self.shots, "time": datetime.now().isoformat(timespec="milliseconds"), **record}
        with open(self.folder / "shots.jsonl", "a") as f:
            f.write(json.dumps(record) + "\n")
        return record

    def pulse(self, record):
        """What the UD3 measured during a pulse."""
        record = {"time": datetime.now().isoformat(timespec="milliseconds"), **record}
        with open(self.folder / "pulses.jsonl", "a") as f:
            f.write(json.dumps(record) + "\n")

    def close(self):
        self._file.close()


class Main(W.QMainWindow):
    # the link calls back from its own threads, signals bring that over to the GUI thread
    sig_telemetry = Signal(dict)
    sig_event = Signal(str)
    sig_log = Signal(str, str)
    sig_lost = Signal(str)
    sig_done = Signal(object, object)
    sig_connected = Signal(object)
    sig_flash = Signal(int, int, str)
    sig_flashed = Signal(str, str)

    def __init__(self):
        super().__init__()
        self.setWindowTitle("UD3 QCW control")
        self.link = UD3Link(self.sig_telemetry.emit, self.sig_event.emit, self.sig_log.emit, self.sig_lost.emit)
        self.log = None
        self.settings = {}
        self.telemetry = {}
        self.sent_ramp = None       # what the UD3 has right now
        self.pulse_shown = 0        # number of the pulse in the plot
        self.pulse_wait = 0
        self.ramp_edited = True     # the plot is not what the UD3 has
        self.connecting = False
        self.history = []
        self.config = load_config()
        self.last_telemetry = 0
        self.signal_lost = False
        self.scope_shot = None      # number of the shot that waits for the scope to arm

        self._build()
        self._build_scope()
        self.sig_telemetry.connect(self.on_telemetry)
        self.sig_event.connect(self.on_event)
        self.sig_log.connect(self.on_log)
        self.sig_lost.connect(self.on_lost)
        self.settings_job = 0
        self.pulse_tries = [0, 0]       # pulse number, how often its recording was asked for
        self.pulse_parts = (0, 0, {})   # recording that is still incomplete: pulse number, points, {first point: data}
        self.pulse_progress = [0, 0]    # pieces of it so far, and how often no new one came
        self.sig_done.connect(lambda callback, reply: callback(reply))
        self.sig_connected.connect(self.on_connected)
        self.sig_flash.connect(self.on_flash_progress)
        self.sig_flashed.connect(self.on_flashed)
        self.flash_dialog = None
        self.legacy_action = self.menuBar().addMenu("Connection").addAction("Switch UD3 from control box (binary) mode")
        self.legacy_action.triggered.connect(self.connect_from_legacy)
        self.firmware_action = self.menuBar().addMenu("Firmware").addAction("Update UD3 firmware...")
        self.firmware_action.triggered.connect(self.update_firmware)
        self.analysis = None        # the window, made when it is first needed
        self.menuBar().addMenu("Analysis").addAction("Ramp analysis").triggered.connect(self.show_analysis)

        shortcut = QtGui.QShortcut(QtGui.QKeySequence(Qt.Key_Escape), self, context=Qt.ApplicationShortcut)
        shortcut.activated.connect(self.estop)
        timer = QtCore.QTimer(self, interval=100)
        timer.timeout.connect(self.link.alive)     # if this window hangs, the coil stops
        timer.timeout.connect(self.check_signal)
        timer.start()
        self.refresh_ports()
        self.ramp_changed()
        self.update_enabled()

    # layout -------------------------------------------------------------

    def _build(self):
        root = W.QWidget()
        self.setCentralWidget(root)
        outer = W.QVBoxLayout(root)
        outer.addLayout(self._build_top())
        middle = W.QHBoxLayout()
        middle.addWidget(self._build_ramp(), 1)
        side = W.QVBoxLayout()
        side.addWidget(self._build_bus())
        side.addWidget(self._build_fire())
        self.analysis_button = self._button("Ramp analysis", self.show_analysis)
        self.analysis_button.setToolTip("Frequency, top voltage, power and spark length during the pulse, from a scope capture\n"
                                        "of the whole ramp (Record: Memory). While that window is open it shows each new capture.")
        side.addWidget(self.analysis_button)
        side.addStretch(1)
        middle.addLayout(side)
        outer.addLayout(middle, 3)
        outer.addWidget(self._build_tabs(), 2)
        for box in self.findChildren(W.QAbstractSpinBox):
            box.setButtonSymbols(W.QAbstractSpinBox.NoButtons)     # arrow keys and typing still work
        self.version_label = W.QLabel("")
        self.statusBar().addPermanentWidget(self.version_label)     # stays put when messages come and go
        self.statusBar().showMessage("Not connected")

    def _build_scope(self):
        """Same Scope panel as RectMon, docked the same way: drag its title bar out to make it a window."""
        self.scope = ScopePanel(self.config, folder=self.scope_folder, log=lambda text: self.on_log("*", text),
                                snapshot=lambda: {"UD3": self.telemetry}, save_cfg=lambda: save_config(self.config))
        self.scope.armed.connect(self.scope_armed)
        self.scope.captured.connect(self.scope_captured)
        self.scope.capture_failed.connect(self.scope_failed)
        dock = W.QDockWidget("Scope", self)
        dock.setObjectName("scope_dock")
        dock.setWidget(self.scope)
        self.addDockWidget(Qt.RightDockWidgetArea, dock)
        self.resizeDocks([dock], [600], Qt.Horizontal)
        action = dock.toggleViewAction()
        action.setText("Scope")
        self.menuBar().addMenu("View").addAction(action)
        for key, restore in (("geometry", self.restoreGeometry), ("window_state", self.restoreState)):
            if self.config.get(key):
                restore(QtCore.QByteArray.fromBase64(self.config[key].encode()))

    @staticmethod
    def _button(text, slot, name=None):
        b = W.QPushButton(text)
        b.clicked.connect(lambda _=False: slot())
        b.setAutoDefault(False)
        if name:
            b.setObjectName(name)
        return b

    def _build_top(self):
        row = W.QHBoxLayout()
        self.port_box = W.QComboBox(minimumWidth=230)
        self.refresh_button = self._button("Refresh", self.refresh_ports)
        self.connect_button = self._button("Connect", self.toggle_connection)
        self.state_label = W.QLabel("NOT CONNECTED")
        self.state_label.setAlignment(Qt.AlignCenter)
        self.state_label.setMinimumWidth(270)
        self.estop_button = self._button("STOP (Esc)", self.estop, "estop")
        self.estop_button.setToolTip("Pulses off, disarm and charger off")
        for w in (self.port_box, self.refresh_button, self.connect_button):
            row.addWidget(w)
        row.addStretch(1)
        row.addWidget(self.state_label)
        row.addStretch(1)
        row.addWidget(self.estop_button)
        return row

    def _build_ramp(self):
        box = W.QGroupBox("Ramp: drag points, double-click to add, right-click to remove")
        layout = W.QVBoxLayout(box)
        self.plot = RampPlot()
        self.plot.changed.connect(self.ramp_changed)
        layout.addWidget(self.plot, 1)

        def spin(low, high, value, suffix, decimals=1):
            s = W.QDoubleSpinBox(minimum=low, maximum=high, value=value, suffix=suffix, decimals=decimals)
            return s

        row = W.QHBoxLayout()
        self.gen_start = spin(0, 100, 10, " %", 0)
        self.gen_end = spin(0, 100, 80, " %", 0)
        self.gen_rise = spin(0.5, MAX_MS, 12, " mS")
        self.gen_hold = spin(0, MAX_MS, 0, " mS")
        self.gen_curve = spin(0.2, 5, 1, "", 2)
        self.gen_curve.setToolTip("1 = straight, above 1 starts slowly, below 1 starts fast")
        for text, w in (("Start", self.gen_start), ("End", self.gen_end), ("Rise", self.gen_rise),
                        ("Hold", self.gen_hold), ("Curve", self.gen_curve)):
            row.addWidget(W.QLabel(text))
            row.addWidget(w)
        row.addWidget(self._button("Make ramp", self.generate))
        row.addStretch(1)
        self.vmax_spin = spin(10, 400, 45, " V", 0)
        self.vmax_spin.setKeyboardTracking(False)
        self.vmax_spin.valueChanged.connect(lambda: self.set_quick("ramp_vmax", self.vmax_spin))
        self.vmax_spin.setToolTip(
            "ramp_vmax: 100% on the ramp is the drive a bus of this voltage gives at full on-time.\n"
            "The UD3 makes up for the real bus voltage, so choose it a bit below what the bus is at the end of a pulse.\n"
            "Disarm to change it. Save to eeprom keeps it through a reboot")
        self.soft_spin = spin(1, 5000, 120, " A", 0)
        self.soft_spin.setKeyboardTracking(False)
        self.soft_spin.valueChanged.connect(lambda: self.set_quick("soft_current", self.soft_spin))
        self.soft_spin.setToolTip(
            "soft_current: the phase shift holds the primary current here when the ramp would take it higher.\n"
            "The hard limit (max_qcw_current) stays as it is. Set this above it to switch the soft one off.\n"
            "Disarm to change it. Save to eeprom keeps it through a reboot")
        layout.addLayout(row)
        row = W.QHBoxLayout()
        row.addWidget(W.QLabel("100% ="))
        row.addWidget(self.vmax_spin)
        row.addWidget(W.QLabel("Hold current at"))
        row.addWidget(self.soft_spin)
        row.addWidget(W.QLabel("Last pulse: dotted = drive given, green = primary current"))
        row.addStretch(1)
        layout.addLayout(row)

        row = W.QHBoxLayout()
        self.ramp_info = W.QLabel()
        self.send_button = self._button("Send to UD3", self.send_ramp)
        self.send_button.setToolTip("Fire and Run do this by themselves. While running, the new ramp starts at the next pulse")
        row.addWidget(self.ramp_info, 1)
        row.addWidget(self._button("Open...", self.open_ramp))
        row.addWidget(self._button("Save...", self.save_ramp))
        row.addWidget(self.send_button)
        layout.addLayout(row)
        return box

    def _build_bus(self):
        self.bus_box = box = W.QGroupBox("Bus")
        box.setFixedWidth(320)
        grid = W.QGridLayout(box)
        self.bus_label = W.QLabel("-- V")
        self.bus_label.setStyleSheet("font-size: 34px; font-weight: 600;")
        self.bus_state = W.QLabel("")
        self.bus_state.setWordWrap(True)
        self.vbus_spin = W.QSpinBox(minimum=20, maximum=400, value=50, suffix=" V")
        self.vbus_spin.setSingleStep(10)
        self.vbus_button = self._button("Set", self.set_vbus)
        self.vbus_spin.lineEdit().returnPressed.connect(self.set_vbus)
        self.charge_on = self._button("Charger on", lambda: self.do("bus on"))
        self.charge_off = self._button("Charger off", lambda: self.do("bus off"))
        self.clear_button = self._button("Clear fault", lambda: self.do("clear"))
        self.battery_label = W.QLabel("Battery --")
        self.temp_label = W.QLabel("Temperature --")
        grid.addWidget(self.bus_label, 0, 0, 1, 2)
        grid.addWidget(self.bus_state, 1, 0, 1, 2)
        grid.addWidget(self.vbus_spin, 2, 0)
        grid.addWidget(self.vbus_button, 2, 1)
        grid.addWidget(self.charge_on, 3, 0)
        grid.addWidget(self.charge_off, 3, 1)
        grid.addWidget(self.battery_label, 4, 0, 1, 2)
        grid.addWidget(self.temp_label, 5, 0, 1, 2)
        grid.addWidget(self.clear_button, 6, 0, 1, 2)
        return box

    def _build_fire(self):
        self.fire_box = box = W.QGroupBox("Fire")
        box.setFixedWidth(320)
        grid = W.QGridLayout(box)
        self.rep_spin = W.QDoubleSpinBox(minimum=0.1, maximum=100, value=1, decimals=1, suffix=" Hz")
        self.rep_spin.setKeyboardTracking(False)
        self.rep_spin.valueChanged.connect(self.set_rep)
        self.count_spin = W.QSpinBox(minimum=0, maximum=65535, value=5)
        self.count_spin.setSpecialValueText("until stopped")
        self.note = W.QLineEdit(placeholderText="Note for the shot log")
        self.scope_check = W.QCheckBox("Capture each shot on the scope")
        self.scope_check.setToolTip("Arms the connected scope (Single), waits until it is ready, then fires.\n"
                                    "If the scope doesn't arm, the coil doesn't fire. A run captures its first pulse.\n"
                                    "Set the trigger in the Scope panel, for example on the primary current")
        self.arm_button = self._button("Arm", self.toggle_arm)
        self.fire_button = self._button("Fire one pulse", lambda: self.fire(1))
        self.run_button = self._button("Run", lambda: self.fire(self.count_spin.value()))
        self.stop_button = self._button("Stop pulsing", lambda: self.do("stop"))
        self.pulse_label = W.QLabel("")
        self.pulse_label.setWordWrap(True)
        self.pulse_label.setMinimumHeight(58)      # three lines
        grid.addWidget(W.QLabel("Rep rate"), 0, 0)
        grid.addWidget(self.rep_spin, 0, 1)
        grid.addWidget(W.QLabel("Pulses per run"), 1, 0)
        grid.addWidget(self.count_spin, 1, 1)
        grid.addWidget(self.note, 2, 0, 1, 2)
        grid.addWidget(self.scope_check, 3, 0, 1, 2)
        grid.addWidget(self.arm_button, 4, 0, 1, 2)
        grid.addWidget(self.fire_button, 5, 0, 1, 2)
        grid.addWidget(self.run_button, 6, 0)
        grid.addWidget(self.stop_button, 6, 1)
        grid.addWidget(self.pulse_label, 7, 0, 1, 2)
        return box

    def _build_tabs(self):
        tabs = W.QTabWidget()
        self.history_plot = pg.PlotWidget(background="#101318")
        self.history_plot.setLabel("left", "Bus (V)")
        self.history_plot.setLabel("bottom", "Seconds ago")
        self.history_plot.showGrid(x=True, y=True, alpha=0.18)
        self.history_plot.setMouseEnabled(False, False)
        self.history_plot.hideButtons()
        self.history_plot.setMenuEnabled(False)
        self.history_plot.setXRange(-60, 0, padding=0)
        self.history_curve = self.history_plot.plot(pen=pg.mkPen(BLUE, width=2))
        self.setpoint_line = pg.InfiniteLine(angle=0, pen=pg.mkPen(DIM, style=Qt.DashLine))
        self.history_plot.addItem(self.setpoint_line)
        tabs.addTab(self.history_plot, "Bus voltage")

        page = W.QWidget()
        layout = W.QVBoxLayout(page)
        self.table = W.QTableWidget(0, 5)
        self.table.setHorizontalHeaderLabels(["Setting", "Value", "Range", "In eeprom", "Meaning"])
        self.table.verticalHeader().hide()
        self.table.horizontalHeader().setStretchLastSection(True)
        self.table.setColumnWidth(0, 150)
        self.table.itemChanged.connect(self.setting_edited)
        self.save_button = self._button("Save to eeprom", self.save_settings)
        row = W.QHBoxLayout()
        row.addWidget(W.QLabel("Double-click a value to change it. Disarm first."), 1)
        row.addWidget(self.save_button)
        layout.addWidget(self.table)
        layout.addLayout(row)
        tabs.addTab(page, "Settings")

        page = W.QWidget()
        layout = W.QVBoxLayout(page)
        self.console = W.QPlainTextEdit(readOnly=True, maximumBlockCount=2000)
        self.console.setFont(QtGui.QFontDatabase.systemFont(QtGui.QFontDatabase.FixedFont))
        self.console_input = W.QLineEdit(placeholderText="Type a console command, for example: help")
        self.console_input.returnPressed.connect(self.console_send)
        layout.addWidget(self.console)
        layout.addWidget(self.console_input)
        tabs.addTab(page, "Console")

        self.shot_table = W.QTableWidget(0, 7)
        self.shot_table.setHorizontalHeaderLabels(["#", "Time", "Pulses", "Bus", "Ramp", "Scope", "Note"])
        self.shot_table.verticalHeader().hide()
        self.shot_table.horizontalHeader().setStretchLastSection(True)
        self.shot_table.setColumnWidth(4, 260)
        self.shot_table.setColumnWidth(5, 170)
        self.shot_table.setEditTriggers(W.QTableWidget.NoEditTriggers)
        tabs.addTab(self.shot_table, "Shot log")
        tabs.setMinimumHeight(260)
        self.tabs = tabs
        return tabs

    # connection ---------------------------------------------------------

    def refresh_ports(self):
        current = self.port_box.currentData()
        current = current or self.config.get("port")
        self.port_box.clear()
        for p in sorted(list_ports.comports()):
            self.port_box.addItem(f"{p.device}  {p.description}", p.device)
        i = self.port_box.findData(current)
        if i >= 0:
            self.port_box.setCurrentIndex(i)

    def toggle_connection(self):
        if self.link.connected:
            self.link_log("disconnect button")
            self.link.close()
            self.disconnected("Disconnected")
            return
        name = self.port_box.currentData()
        if not name:
            self.error("No serial port found. Plug in the adapter and press Refresh.")
            return
        self.start_connecting(name)

    def start_connecting(self, name, from_legacy=False):
        self.connecting = True
        self.statusBar().showMessage(f"Connecting to {name}...")
        self.update_enabled()

        def work():
            try:
                if from_legacy:
                    switch_legacy_to_console(name)
                self.link.connect(name)
                self.sig_connected.emit((name, from_legacy, None))
            except Exception as e:
                self.sig_connected.emit((name, from_legacy, e))

        threading.Thread(target=work, daemon=True).start()

    def on_connected(self, result):
        name, from_legacy, problem = result
        self.connecting = False
        if problem is not None:
            self.disconnected("Not connected")
            self.link_log(f"{name}: could not connect: {problem}")
            if isinstance(problem, UD3Error):
                text = (f"{name} opened, but the UD3 did not answer.\n\n"
                        "Is it powered, was it switched on at least 3 seconds ago, and is this the right port? "
                        "After a dropped Bluetooth connection, wait 10 seconds and try again.")
                if not from_legacy:
                    text += ("\n\nOnly if you set it to control box mode yourself (comm_mode 2, or the legacy command): "
                             "use Connection > Switch UD3 from control box mode.")
            else:
                text = f"Could not open {name}:\n\n{problem}"
            W.QMessageBox.warning(self, "Not connected", text)
            return
        self.link_log(f"{name}: connected, {self.link.version}, round trip {self.link.round_trip * 1000:.0f} mS")
        self.version_label.setText("Firmware " + self.link.version.split(" points")[0])
        self.config["port"] = name
        save_config(self.config)
        self.log = SessionLog()
        self.last_telemetry = time.monotonic()
        self.shot_table.setRowCount(0)
        self.history.clear()
        self.sent_ramp = None
        self.vbus_spin.setMaximum(self.link.vbus_max)
        self.statusBar().showMessage(f"Connected to {name}, {self.link.version.split(' points')[0]}. Logging to {self.log.folder}")
        self.do("telem 100")
        self.do("vbus", lambda r: self.vbus_spin.setValue(int(r.text.split()[0])))
        self.do(f"rep {self.rep_spin.value():.1f}")
        self.read_settings()
        self.update_enabled()

    def connect_from_legacy(self):
        name = self.port_box.currentData()
        if name and not self.link.connected:
            self.start_connecting(name, from_legacy=True)
        else:
            self.error("Disconnect first" if name else "Choose the UD3's serial port first")

    @staticmethod
    def link_log(text):
        """UD3_logs/connection.log: when and why connections came and went."""
        try:
            LOG_ROOT.mkdir(parents=True, exist_ok=True)
            with open(LOG_ROOT / "connection.log", "a", encoding="utf-8") as f:
                f.write(f"{datetime.now().isoformat(timespec='milliseconds')} {text}\n")
        except OSError:
            pass

    def on_lost(self, reason):
        self.link_log(f"{self.config.get('port')}: LOST: {reason} ({self.link.damaged_lines} damaged lines)")
        self.disconnected("Connection lost")
        self.connection_lost_box = W.QMessageBox(
            W.QMessageBox.Warning, "Connection lost",
            f"Windows reported a problem with the serial port:\n\n{reason}\n\n"
            "The UD3 stops pulsing by itself after 1 second and turns the charger off after 3.", W.QMessageBox.Ok, self)
        self.connection_lost_box.open()     # doesn't hold anything up

    def disconnected(self, text):
        if self.log:
            self.log.close()
            self.log = None
        self.telemetry = {}
        self.version_label.setText("")
        self.signal_lost = False
        self.cancel_scope_shot()
        self.bus_label.setText("-- V")
        self.bus_state.setText("")
        self.statusBar().showMessage(text)
        self.update_enabled()

    # firmware update ----------------------------------------------------

    def update_firmware(self):
        name = self.port_box.currentData()
        if not name:
            self.error("Choose the UD3's serial port first")
            return
        path, _ = W.QFileDialog.getOpenFileName(self, "Firmware file", self.config.get("firmware", ""),
                                                "UD3 firmware (*.cyacd)")
        if path:
            self.start_flash(name, path)

    def start_flash(self, name, path):
        try:
            rows = len(load_cyacd(path)[2])
        except FlashError as e:
            W.QMessageBox.warning(self, "Firmware", str(e))
            return
        built = datetime.fromtimestamp(Path(path).stat().st_mtime).strftime("%Y-%m-%d %H:%M")
        if W.QMessageBox.question(
                self, "Update firmware", f"Write {Path(path).name}, built {built}, to the UD3 on {name}?\n\n"
                "Switch the inverter supply off first. The UD3 stops the coil and restarts, and nothing "
                "protects the bridge during the update.") != W.QMessageBox.Yes:
            return
        self.config["firmware"] = path
        save_config(self.config)
        if self.link.connected:
            self.link.close()
        self.disconnected("Updating firmware")
        self.connecting = True
        self.update_enabled()
        self.flash_dialog = W.QProgressDialog("Looking for the UD3", None, 0, rows, self)     # no cancel button
        self.flash_dialog.setWindowTitle("Updating firmware")
        self.flash_dialog.setWindowModality(Qt.WindowModal)
        self.flash_dialog.setWindowFlag(Qt.WindowCloseButtonHint, False)
        self.flash_dialog.setAutoClose(False)
        self.flash_dialog.setMinimumDuration(0)
        self.flash_dialog.show()

        def work():
            try:
                time.sleep(0.3)         # Windows needs a moment to let go of the port
                flash(name, path, self.sig_flash.emit)
                time.sleep(3)           # restart
                self.sig_flashed.emit(name, "")
            except Exception as e:
                self.sig_flashed.emit(name, str(e))

        threading.Thread(target=work, daemon=True).start()

    def on_flash_progress(self, done, total, text):
        if self.flash_dialog:
            self.flash_dialog.setLabelText(text)
            self.flash_dialog.setValue(done)

    def on_flashed(self, name, problem):
        self.flash_dialog.close()
        self.flash_dialog = None
        self.connecting = False
        if problem:
            self.disconnected("Firmware update failed")
            W.QMessageBox.warning(self, "Firmware update failed", problem)
        else:
            self.link_log(f"{name}: firmware updated from {self.config.get('firmware')}")
            self.start_connecting(name)

    # commands -----------------------------------------------------------

    def do(self, command, on_ok=None, timeout=1.0, on_error=None, background=False, sink=None):
        def finished(future):
            try:
                reply = future.result()
                text = None if reply.ok else f"{(command if isinstance(command, str) else command[0]).split()[0]}: {reply.text}"
            except Exception as e:
                reply, text = None, str(e)
            if text is None:
                if on_ok:
                    self.sig_done.emit(on_ok, reply)
            else:
                self.sig_done.emit(on_error or self.error, text)

        self.link.send(command, timeout, background, sink).add_done_callback(finished)

    def error(self, text):
        self.statusBar().showMessage(text)
        self.statusBar().setStyleSheet(f"color: {AMBER};")
        QtCore.QTimer.singleShot(6000, lambda: self.statusBar().setStyleSheet(""))

    def estop(self):
        self.cancel_scope_shot()
        try:
            self.link.estop()
        except Exception as e:
            if self.link.connected:
                self.error(f"STOP COULD NOT BE SENT: {e}. Cut the power.")

    def toggle_arm(self):
        self.do("disarm" if self.telemetry.get("armed") else "arm")

    def set_vbus(self):
        self.vbus_spin.interpretText()

        def done(reply):
            if "(" in reply.text:
                self.error("Bus: " + reply.text.split(" ", 1)[1].strip("()"))

        self.do(f"vbus {self.vbus_spin.value()}", done)

    def set_quick(self, name, box):
        """The settings that have their own box next to the ramp."""
        if name not in self.settings or box.value() == self.settings[name]["value"]:
            return

        def refused(text):
            self.error(text)
            self.read_settings()    # put the real value back

        self.do(f"set {name} {box.value():.0f}", lambda r: self.read_setting(name), on_error=refused)

    def set_rep(self):
        self.ramp_changed()
        if self.link.connected:
            self.do(f"rep {self.rep_spin.value():.1f}")

    def fire(self, count):
        try:
            ramp = ramp_from_breakpoints(self.plot.points)
        except UD3Error as e:
            self.error(str(e))
            return
        points = [list(p) for p in self.plot.points]
        vmax = self.settings.get("ramp_vmax", {}).get("value")
        scale = f" of {vmax} V" if vmax else ""
        with_scope = self.scope_check.isChecked()
        if with_scope and (not self.scope.is_connected() or self.scope.is_busy()):
            self.error("Not fired: the scope is busy" if self.scope.is_connected() else
                       "Not fired: connect the scope, or untick 'Capture each shot on the scope'")
            return
        number = self.log.shots + 1
        command = "fire" if count == 1 else "run" if count == 0 else f"run {count}"

        def fired(_reply):
            if not self.log:
                return
            record = self.log.shot({
                "pulses": count, "rep_hz": self.rep_spin.value(), "note": self.note.text(),
                "vbus_set": self.telemetry.get("vbus_set"), "vbus_actual": self.telemetry.get("bus_v"),
                "scope_label": f"shot_{number:03d}" if with_scope else None,
                "breakpoints": points, "ramp": list(ramp),
                "settings": {name: s["value"] for name, s in self.settings.items()},
            })
            row = self.shot_table.rowCount()
            self.shot_table.insertRow(row)
            shape = f"{points[0][1]:.0f} to {points[-1][1]:.0f}%{scale} in {points[-1][0]:.1f} mS, {len(points)} points"
            for col, text in enumerate((record["shot"], record["time"][11:19], count or "until stopped",
                                        f"{record['vbus_actual']} V", shape, "waiting" if with_scope else "", record["note"])):
                self.shot_table.setItem(row, col, W.QTableWidgetItem(str(text)))
            self.shot_table.scrollToBottom()

        def refused(text):
            self.scope.cancel()
            self.error(text)

        def ready():        # the ramp got there
            if not with_scope:
                self.do(command, fired)
                return
            self.scope_shot = number
            self.fire_when_armed = lambda: self.do(command, fired, on_error=refused)
            self.scope.request("single", f"shot_{number:03d}", timeout=5, source=f"shot {number}", wait_shot=True,
                               shot=number, extra={"shot": number, "breakpoints": points, "rep_hz": self.rep_spin.value()})
            self.update_enabled()

        self.upload(ramp, ready)

    # scope --------------------------------------------------------------

    def scope_folder(self):
        return str(self.log.folder / "scope" if self.log else LOG_ROOT / datetime.now().strftime("scope_%Y-%m-%d"))

    def scope_armed(self, job):
        if self.scope_shot is not None and self.scope_shot == job.get("shot"):
            self.scope_shot = None
            self.fire_when_armed()
        else:                       # stopped in the meantime
            self.scope.cancel()

    def cancel_scope_shot(self):
        if self.scope_shot is not None:
            self.scope_shot = None
            self.scope.cancel()

    def show_scope_result(self, shot, text):
        for row in range(self.shot_table.rowCount()):
            if self.shot_table.item(row, 0).text() == str(shot):
                self.shot_table.setItem(row, 5, W.QTableWidgetItem(text))

    def show_analysis(self):
        if self.analysis is None:
            self.analysis = AnalysisWindow(self.config, lambda: save_config(self.config), LOG_ROOT)
        first = not self.analysis.isVisible()
        self.analysis.show()
        self.analysis.raise_()
        self.analysis.activateWindow()
        if first and self.scope.last_dir and self.analysis.capture is None:
            self.analysis.open_folder(self.scope.last_dir)

    def scope_captured(self, result):
        if self.analysis and not result.get("png_only"):
            self.analysis.captured(result["dir"])
        if result.get("shot"):
            self.show_scope_result(result["shot"], Path(result["dir"]).name)

    def scope_failed(self, text, job):
        if not job.get("shot"):
            return
        if self.scope_shot == job["shot"]:
            self.scope_shot = None
            self.error(f"Not fired: {text}")
            self.update_enabled()
        else:
            self.show_scope_result(job["shot"], text)

    def upload(self, ramp, then=None):
        if ramp == self.sent_ramp:
            if then:
                then()
            return
        commands = self.link.ramp_commands(ramp)

        def done(_reply):
            self.sent_ramp = ramp
            self.ramp_changed()
            if then:
                then()

        self.do(commands[:-1], lambda _reply: self.do(commands[-1], done))

    def send_ramp(self):
        try:
            self.upload(ramp_from_breakpoints(self.plot.points))
        except UD3Error as e:
            self.error(str(e))

    def console_send(self):
        text = self.console_input.text().strip()
        self.console_input.clear()
        if not text:
            return
        if not text.isascii():
            self.error("Plain ASCII only")
            return
        word = text.split()[0]
        if word in ("echo", "telem", "legacy", "reboot"):
            self.error(f"'{word}' would break this window's connection. Use a terminal program for it.")
            return
        if word in ("ramp", "rl", "rc"):
            self.sent_ramp = None
        self.do(text, lambda r: self.read_settings() if word in ("set", "save") else None, timeout=5)

    # settings -----------------------------------------------------------

    def read_settings(self):
        """All of them in one go over a cable. Over Bluetooth a few at a time, so that other commands get a turn too, and
        until every one has arrived."""
        link = self.link
        found = {}
        self.settings_job += 1          # a newer one replaces this
        job = self.settings_job

        def missing():
            return [name for name in SETTINGS if name not in found]

        def add(lines):
            for line in lines:
                if line.startswith("P,") and line.count(",") >= 6:
                    found[line.split(",")[1]] = line

        def show():
            order = [name for name in SETTINGS if name in found] + [name for name in found if name not in SETTINGS]
            self.show_settings([found[name] for name in order])

        def ask(useless=0):
            """useless: how many times in a row nothing new came back"""
            names = missing()
            if job != self.settings_job or not link.connected:
                return
            if not names:
                show()
                return
            if useless >= 8:
                show()
                self.error(f"{len(names)} settings did not get through: {', '.join(names)}")
                return
            k = useless % len(names)        # don't get stuck on one that this firmware may not have
            names = (names[k:] + names[:k])[:1 if useless else 4]
            sink = []

            def done(_):
                before = len(found)
                add(line for _, line in sink)
                if len(found) // 10 != before // 10:
                    show()
                ask(0 if len(found) > before else useless + 1)

            self.do([f"get {name}" for name in names], done, timeout=0.5, on_error=done, background=True, sink=sink)

        def got(reply):
            add(reply.lines)
            ask()

        if link.slow:
            ask()
        else:
            self.do("get", got, timeout=2.0, on_error=lambda text: ask())

    def read_setting(self, name):
        """After a change: only the one."""
        self.do(f"get {name}", lambda reply: self.show_settings(reply.lines, True), on_error=lambda text: self.read_settings())

    def show_settings(self, lines, keep=False):
        if not keep:
            self.settings = {}
        for line in lines:
            parts = line.split(",", 6)
            if len(parts) == 7 and parts[0] == "P":
                _, name, value, low, high, saved, text = parts
                self.settings[name] = {"value": int(value), "low": low, "high": high, "saved": saved == "saved", "help": text}
        self.table.blockSignals(True)
        self.table.setRowCount(len(self.settings))
        for row, (name, s) in enumerate(self.settings.items()):
            for col, text in enumerate((name, s["value"], f"{s['low']} to {s['high']}", "yes" if s["saved"] else "NOT SAVED", s["help"])):
                item = W.QTableWidgetItem(str(text))
                if col != 1:
                    item.setFlags(item.flags() & ~Qt.ItemIsEditable)
                if col == 3 and not s["saved"]:
                    item.setForeground(QtGui.QColor(AMBER))
                self.table.setItem(row, col, item)
        self.table.blockSignals(False)
        for name, box in (("ramp_vmax", self.vmax_spin), ("soft_current", self.soft_spin)):
            if name in self.settings:
                box.blockSignals(True)
                box.setValue(self.settings[name]["value"])
                box.blockSignals(False)
        self.ramp_changed()

    def setting_edited(self, item):
        if item.column() != 1:
            return
        name = self.table.item(item.row(), 0).text()

        def refused(text):
            self.error(text)
            self.read_settings()    # put the real value back

        self.do(f"set {name} {''.join(item.text().split()) or '?'}", lambda r: self.read_setting(name), on_error=refused)

    def save_settings(self):
        self.do("save", lambda r: self.read_settings(), timeout=10)

    # ramp ---------------------------------------------------------------

    def generate(self):
        start, end = self.gen_start.value(), self.gen_end.value()
        rise, hold, curve = self.gen_rise.value(), self.gen_hold.value(), self.gen_curve.value()
        if rise + hold > MAX_MS:
            self.error(f"Rise and hold together can be {MAX_MS:.0f} mS at most")
            return
        steps = 1 if curve == 1 else 8
        points = [[round(rise * i / steps, 1), round(start + (end - start) * (i / steps) ** curve, 1)] for i in range(steps + 1)]
        if hold:
            points.append([round(rise + hold, 1), end])
        self.plot.set_points(points)

    def ramp_changed(self):
        length = self.plot.points[-1][0]
        rep = self.rep_spin.value()
        duty = length * rep / 10
        text = f"{length:.1f} mS at {rep:.1f} Hz is {duty:.1f}% duty"
        bad = False
        if "max_qcw_duty" in self.settings and "max_qcw_pw" in self.settings:
            max_duty = self.settings["max_qcw_duty"]["value"] / 10
            max_ms = self.settings["max_qcw_pw"]["value"] / 100
            text += f" (limits {max_ms:.0f} mS, {max_duty:.0f}%)"
            bad = length >= max_ms or duty >= max_duty
        if "ramp_vmax" in self.settings:
            peak = max(p[1] for p in self.plot.points) * self.settings["ramp_vmax"]["value"] / 100
            text += f". Peak {peak:.0f} V"
            if self.telemetry.get("bus_command") == 1 and peak > self.telemetry.get("vbus_set", 0):
                text += f", more than the {self.telemetry['vbus_set']} V bus"
        try:
            sent = ramp_from_breakpoints(self.plot.points) == self.sent_ramp
        except UD3Error:
            sent = False
        self.ramp_edited = not sent
        if self.link.connected:
            text += ". In the UD3" if sent else ". Not sent yet"
        self.ramp_info.setText(text)
        self.ramp_info.setStyleSheet(f"color: {RED};" if bad else f"color: {DIM};")

    def save_ramp(self):
        name, _ = W.QFileDialog.getSaveFileName(self, "Save ramp", "ramp.json", "Ramp (*.json)")
        if name:
            try:
                Path(name).write_text(json.dumps({"breakpoints_ms_percent": self.plot.points}, indent=1))
            except OSError as e:
                self.error(f"Could not save: {e}")

    def open_ramp(self):
        name, _ = W.QFileDialog.getOpenFileName(self, "Open ramp", "", "Ramp (*.json)")
        if name:
            self.load_ramp(name)

    def load_ramp(self, name):
        try:
            points = json.loads(Path(name).read_text())["breakpoints_ms_percent"]
            points = sorted([round(float(x), 1), float(y)] for x, y in points)
            if len(points) < 2 or points[0][0] != 0 or any(not 0 <= y <= 100 for _, y in points):
                raise ValueError("needs at least 2 points, starting at 0 mS, between 0 and 100%")
            ramp_from_breakpoints(points)
        except (OSError, ValueError, KeyError, TypeError, UD3Error) as e:
            self.error(f"Could not open that ramp: {e}")
            return
        self.plot.set_points(points)

    # updates from the UD3 -------------------------------------------------

    def on_telemetry(self, t):
        if not self.log:
            return
        self.telemetry = t
        self.last_telemetry = time.monotonic()
        if self.signal_lost:
            self.link_log("telemetry is back")
        self.signal_lost = False
        self.log.telemetry(t)
        self.bus_label.setText(f"{t['bus_v']} V")
        state = BUS_STATUS[t["bus_status"]] if t["bus_status"] < len(BUS_STATUS) else "?"
        if t["bus_command"] == 2:
            fault = BUS_STATUS[t["bus_fault"]] if t["bus_fault"] < len(BUS_STATUS) else "?"
            self.bus_state.setText(f"FAULT: {fault}")
        elif not t["uvlo_ok"]:
            self.bus_state.setText("Gate drive supply is too low")
        elif self.settings.get("ps_scheme", {}).get("value", 1) not in (1, 3):
            self.bus_state.setText(f"Charger {state}. Setpoint is not used: ps_scheme is not 1 (SLR boost)")
        else:
            self.bus_state.setText(f"Charger {state}, setpoint {t['vbus_set']} V")
        self.bus_state.setStyleSheet(f"color: {RED};" if t["bus_command"] == 2 or not t["uvlo_ok"] else f"color: {DIM};")
        self.battery_label.setText(f"Battery {t['batt_v']} V, {t['batt_ca'] / 100:.1f} A, {t['power_w']} W")
        self.temp_label.setText(f"Temperature {t['temp1']} C, {t['temp2']} C")
        text = f"{t['pulses']} pulses since boot, {t['limited']} cut short by the limiter"
        if t["pulses"] and "bus_end" in t:
            text += f"\nLast pulse: bus {t['bus_start'] / 10:.1f} to {t['bus_end'] / 10:.1f} V"
            if t["sat_point"]:
                text += f", too low from {(t['sat_point'] - 1) * TICK_MS:.1f} mS"
        if t["pulses"] and self.link.slow and self.link.firmware < (4, 9):
            text += "\nNo recordings over Bluetooth: that needs firmware 4.9"
        if t["pulses"] and "i_peak" in t:
            text += f"\nPeak {t['i_peak'] / 10:.0f} A"
            if t["soft_point"]:
                text += f", held back from {(t['soft_point'] - 1) * TICK_MS:.1f} mS"
        if t["pulses"] and t.get("start_result"):
            text += ". " + {
                START_LIT: "Spark after {:.1f} mS, then the ramp",
                START_MISSED: "No spark seen in {:.1f} mS",
                START_LOST: "Lost sync with the current, pulse ended",
            }.get(t["start_result"], "").format(t["start_len"] * TICK_MS)
        if t["pulses"] and t.get("freq_low"):
            text += f"\nLowest frequency {t['freq_low'] / 10:.0f} kHz"
            if t["freq_point"]:
                text += f", pulse ended by min_freq at {(t['freq_point'] - 1) * TICK_MS:.1f} mS"
        self.pulse_label.setText(text)
        self.fetch_pulse(t)
        # only while the plot still shows the ramp that was played
        shown = t.get("sat_point") and self.sent_ramp is not None and not self.ramp_edited
        self.plot.show_limit((t["sat_point"] - 1) * TICK_MS if shown else None)
        shown = t.get("soft_point") and self.sent_ramp is not None and not self.ramp_edited
        self.plot.show_held((t["soft_point"] - 1) * TICK_MS if shown else None)
        now = time.monotonic()
        self.history.append((now, t["bus_v"]))
        while now - self.history[0][0] > 60:
            self.history.pop(0)
        self.history_curve.setData([a - now for a, _ in self.history], [v for _, v in self.history])
        self.setpoint_line.setValue(t["vbus_set"])
        self.history_plot.setYRange(0, max(60, t["vbus_set"], *(v for _, v in self.history)) * 1.1, padding=0)
        self.update_enabled()

    def fetch_pulse(self, t):
        """Reads the UD3's recording of the last pulse. In a fast run that is not every pulse."""
        now = time.monotonic()
        if "i_peak" not in t or t["pulses"] in (0, self.pulse_shown) or now < self.pulse_wait or self.connecting:
            return
        if self.link.slow and self.link.firmware < (4, 9):
            return                      # can't be had in pieces, and in one go it doesn't get through
        self.pulse_wait = now + 5       # one at a time, but don't wait forever for a lost answer
        if self.pulse_tries[0] != t["pulses"]:
            self.pulse_tries = [t["pulses"], 0]
        self.pulse_tries[1] += 1
        pieces = self.link.slow
        if self.pulse_tries[1] > (10 if pieces else 4):     # don't keep a bad link busy with it
            self.pulse_shown = t["pulses"]
            self.error(f"The recording of pulse {t['pulses']} did not get through")
            return

        def got(reply, sink=None):
            self.pulse_wait = time.monotonic() + (0 if pieces else 0.3)
            try:
                if sink is None:
                    sink = [(reply.text, line) for line in reply.lines]
                for answer, line in sink:
                    if not answer or not line.startswith("D,"):
                        continue
                    if self.pulse_parts[:2] != (*map(int, answer.split()),):
                        self.pulse_parts = (*map(int, answer.split()), {})
                    # keep the good lines, so a damaged one only costs another round
                    _, first, text = line.split(",")
                    self.pulse_parts[2][int(first)] = text
                number, points, parts = self.pulse_parts
                if not points:
                    return
                data = "".join(parts.get(i, "") for i in range(0, points, 16))
                if len(data) != points * 5:
                    if pieces:
                        self.pulse_wait = time.monotonic() + 5
                        missing = [i for i in range(0, points, 16) if i not in parts]
                        if not missing or len(parts) == self.pulse_progress[0]:
                            self.pulse_progress[1] += 1
                            if not missing or self.pulse_progress[1] > 8:
                                self.pulse_wait = time.monotonic() + 0.3
                                self.pulse_progress = [0, 0]
                                return
                        else:
                            self.pulse_progress = [len(parts), 0]
                        sink = []
                        self.do([f"log {i} 16" for i in missing[:4]], lambda _: got(None, sink), timeout=0.5,
                                on_error=lambda _: got(None, sink), background=True, sink=sink)
                    return
                amps = [int(data[i:i + 3], 16) / 10 for i in range(0, len(data), 5)]
                drive = [round(int(data[i:i + 2], 16) / 2.55, 1) for i in range(3, len(data), 5)]
            except (ValueError, IndexError):
                return
            if number == self.pulse_shown or not points:
                return      # the new one is still going
            self.pulse_shown = number
            start = t.get("start_len", 0) if number == t["pulses"] else 0
            self.plot.show_pulse(amps, drive, start)
            if self.log:
                used = {name: self.settings[name]["value"] for name in ("ramp_vmax", "soft_current", "start_current") if name in self.settings}
                if number == t["pulses"] and "start_len" in t:
                    used.update(start_len=t["start_len"], start_result=t["start_result"])
                if number == t["pulses"] and "freq_low" in t:
                    used.update(freq_low=t["freq_low"], freq_point=t["freq_point"])
                self.log.pulse({"pulse": number, **used, "tick_ms": TICK_MS, "amps": amps, "drive": drive})

        def lost(text):
            self.pulse_wait = time.monotonic() + 0.3

        self.do("log 0 16" if pieces else "log", got, timeout=2.0, on_error=lost, background=True)

    def on_event(self, text):
        self.statusBar().showMessage(f"UD3: {text}")

    def on_log(self, direction, text):
        self.console.appendPlainText(f"{direction} {text}")

    def check_signal(self):
        """Over Bluetooth a dead link doesn't have to give an error, the data just stops."""
        if self.log and not self.signal_lost and time.monotonic() - self.last_telemetry > SIGNAL_LOST_S:
            self.signal_lost = True
            self.link_log("no telemetry for 1 second, port is still open")
            self.cancel_scope_shot()
            self.update_enabled()

    def update_enabled(self):
        on = self.link.connected and not self.connecting
        t = self.telemetry
        armed, running = bool(t.get("armed")), bool(t.get("running"))
        fault = t.get("bus_command") == 2
        self.connect_button.setText("Disconnect" if on else "Connect")
        self.connect_button.setEnabled(not self.connecting)
        self.port_box.setEnabled(not on and not self.connecting)
        self.refresh_button.setEnabled(not on and not self.connecting)
        self.estop_button.setEnabled(on)
        self.firmware_action.setEnabled(not self.connecting)
        self.bus_box.setEnabled(on)
        self.fire_box.setEnabled(on)
        self.send_button.setEnabled(on)
        self.vmax_spin.setEnabled(on and not armed and "ramp_vmax" in self.settings)
        self.soft_spin.setEnabled(on and not armed and "soft_current" in self.settings)
        self.console_input.setEnabled(on)
        self.table.setEnabled(on and not armed)
        self.save_button.setEnabled(on and not armed)
        self.clear_button.setVisible(fault)
        can_fire = on and armed and not running and not self.signal_lost and self.scope_shot is None
        self.fire_button.setEnabled(can_fire)
        self.run_button.setEnabled(can_fire)
        self.stop_button.setEnabled(on and running)
        self.arm_button.setText("ARMED, press to disarm" if armed else "Arm")
        name = "armed" if armed else ""
        if self.arm_button.objectName() != name:
            self.arm_button.setObjectName(name)
            self.arm_button.style().unpolish(self.arm_button)
            self.arm_button.style().polish(self.arm_button)
        if not on:
            text, color = "NOT CONNECTED", DIM
        elif self.signal_lost:
            text, color = "NO SIGNAL FROM UD3", RED
        elif fault or t.get("uvlo_ok") == 0:
            text, color = "FAULT", RED
        elif running:
            text, color = "FIRING", RED
        elif armed:
            text, color = "ARMED", AMBER
        elif t.get("bus_v", 0) > 60:
            text, color = "DISARMED, BUS IS LIVE", AMBER
        else:
            text, color = "DISARMED", GREEN
        self.state_label.setText(text)
        self.state_label.setStyleSheet(f"font-size: 20px; font-weight: 700; color: {color};")

    def closeEvent(self, event):
        if self.flash_dialog:
            event.ignore()      # wait for the update
            return
        self.link.close()
        self.scope.shutdown()
        if self.analysis:
            self.analysis.close()
        self.config["geometry"] = bytes(self.saveGeometry().toBase64()).decode()
        self.config["window_state"] = bytes(self.saveState().toBase64()).decode()
        save_config(self.config)
        if self.log:
            self.log.close()
        event.accept()


def main():
    app = W.QApplication(sys.argv)
    app.setStyle("Fusion")
    app.setStyleSheet(STYLE)
    pg.setConfigOptions(antialias=True, foreground=DIM)
    window = Main()
    if not window.config.get("geometry"):
        window.resize(1840, 940)
    window.show()
    sys.exit(app.exec())


if __name__ == "__main__":
    main()
