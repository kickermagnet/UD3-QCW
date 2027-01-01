"""The Ramp analysis window: what ramp_analysis.py makes of a scope capture, next to the ramp of the UD3.

Opens from the GUI (Analysis menu, or the button under Fire), or on its own with "python ui_analysis.py [FOLDER]"."""
import json
import sys
import threading
from pathlib import Path

import numpy as np
import pyqtgraph as pg
from PySide6 import QtCore, QtGui, QtWidgets as W
from PySide6.QtCore import Qt, Signal

import ramp_analysis as A

LOG_ROOT = Path.home() / "UD3_logs"
SURFACE, GRID, TEXT, DIM = "#101318", "#343b46", "#e4e8ee", "#8f9aa8"
BLUE, ORANGE, AQUA, AMBER = "#338ced", "#e76624", "#00a888", "#ffb340"
NOT_USED = "(none)"
LOOK_BACK = 200         # captures in the list


class Panel(pg.PlotWidget):
    """One plot. The line above it is title, legend and, with the mouse over a plot, the values at that moment."""

    moved = Signal(object)

    def __init__(self, title, unit, digits=0):
        super().__init__(background=SURFACE)
        self.title, self.unit, self.digits = title, unit, digits
        self.setMinimumSize(300, 170)
        item = self.getPlotItem()
        item.showGrid(x=True, y=True, alpha=0.15)
        item.setMenuEnabled(False)
        item.hideButtons()
        item.getAxis("left").setWidth(44)
        item.getAxis("left").enableAutoSIPrefix(False)
        item.getAxis("bottom").enableAutoSIPrefix(False)
        item.vb.setMouseEnabled(True, False)
        self.curves = []        # (name, colour, x, y)
        self.cursor = pg.InfiniteLine(angle=90, pen=pg.mkPen(DIM, width=1))
        self.strike = pg.InfiniteLine(angle=90, pen=pg.mkPen(AMBER, width=1, style=Qt.DashLine), label="strike",
                                      labelOpts={"position": 0.93, "color": AMBER, "anchors": [(1, 0.5), (0, 0.5)]})
        self.scene().sigMouseMoved.connect(self._mouse)

    def start(self):
        self.clear()
        self.curves = []
        self.addItem(self.cursor, ignoreBounds=True)
        self.cursor.hide()

    def curve(self, name, colour, x, y, dashed=False, faint=False, band=None):
        y = np.where(np.isfinite(y), y, np.nan)
        pen = pg.mkPen(colour, width=1.3 if faint or dashed else 2, style=Qt.DashLine if dashed else Qt.SolidLine)
        if faint:
            c = QtGui.QColor(colour)
            c.setAlpha(130)
            pen = pg.mkPen(c, width=1.3, style=Qt.DotLine)
        if band is not None:
            soft = QtGui.QColor(colour)
            soft.setAlpha(45)
            ok = np.isfinite(y) & np.isfinite(band)
            if ok.sum() > 2:
                lo = pg.PlotCurveItem(x[ok], (y - band)[ok], pen=pg.mkPen(None))
                hi = pg.PlotCurveItem(x[ok], (y + band)[ok], pen=pg.mkPen(None))
                for c in (lo, hi):
                    self.addItem(c, ignoreBounds=True)
                self.addItem(pg.FillBetweenItem(lo, hi, brush=soft), ignoreBounds=True)
        self.plot(x, y, pen=pen, connect="finite")
        if not faint:
            self.curves.append((name, colour, x, y, dashed))

    def finish(self, strike=None, top=None):
        if strike is not None:
            self.strike.setValue(strike)
            self.addItem(self.strike, ignoreBounds=True)
        # show short peaks, but don't let a glitch squash everything
        ys = [min(np.nanmax(y), 1.8 * np.nanpercentile(y, 97)) for _, _, _, y, _ in self.curves if np.isfinite(y).any()]
        if top is None and ys:
            top = max(ys) * 1.12
        if top and top > 0:
            self.setYRange(0, top, padding=0)
        self.show_values(None)

    def show_values(self, x):
        parts = [f"<span style='color:{TEXT};font-weight:600'>{self.title}</span> <span style='color:{DIM}'>{self.unit}</span>"]
        for name, colour, xs, ys, dashed in self.curves:
            value = ""
            if x is not None and len(xs) and xs[0] <= x <= xs[-1]:
                y = ys[int(np.argmin(np.abs(xs - x)))]
                value = f" <b>{y:.{self.digits}f}</b>" if np.isfinite(y) else " -"
            if name or value:
                mark = "- -" if dashed else "&#9632;"
                parts.append(f"<span style='color:{colour}'>{mark}</span><span style='color:{TEXT}'> {name}{value}</span>")
        self.setTitle("&nbsp;&nbsp;".join(parts), size="9pt", justify="left")
        if x is None:
            self.cursor.hide()
        else:
            self.cursor.setValue(x)
            self.cursor.show()

    def _mouse(self, pos):
        vb = self.getPlotItem().vb
        inside = vb.sceneBoundingRect().contains(pos)
        self.moved.emit(vb.mapSceneToView(pos).x() if inside else None)

    def leaveEvent(self, event):
        self.moved.emit(None)
        super().leaveEvent(event)


class AnalysisWindow(W.QMainWindow):
    """config, save_config: the GUI's settings, to remember the coil. estop: what Esc does in this window."""

    sig_done = Signal(int, object)      # number of the job, result or error
    sig_progress = Signal(int, float)

    def __init__(self, config=None, save_config=None, log_root=LOG_ROOT, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Ramp analysis")
        self.config = config if config is not None else {}
        self._save_config = save_config or (lambda: None)
        self.log_root = Path(log_root)
        self.coils = A.load_coils()
        self.job = 0
        self.busy = False
        self.capture = self.phasors = self.result = self.reference = None
        self.lengths = {}               # typed in since the start, metres by folder
        self._filling = False
        self._build()
        self.sig_done.connect(self._done)
        self.sig_progress.connect(self._progress)
        self.resize(1560, 980)

    # layout -------------------------------------------------------------

    def _build(self):
        root = W.QWidget()
        self.setCentralWidget(root)
        outer = W.QVBoxLayout(root)
        row = W.QHBoxLayout()
        outer.addLayout(row)
        self.pick = W.QComboBox()
        self.pick.setMinimumWidth(330)
        self.pick.setMaxVisibleItems(30)
        self.pick.setToolTip("The scope captures in UD3_logs, newest first")
        self.pick.activated.connect(lambda _i: self.open_folder(self.pick.currentData()))
        self.coil_box = W.QComboBox()
        self.coil_box.activated.connect(lambda _i: self._coil_picked())
        self.length_edit = W.QLineEdit(placeholderText="not measured")
        self.length_edit.setFixedWidth(110)
        self.length_edit.setToolTip("How long the spark got, in inches. The capacitance then gives its length during the pulse.\n"
                                    "Without it, the pF per metre of the coil is used. A label such as 81\" strike fills this in.")
        self.length_edit.editingFinished.connect(self._length_edited)
        row.addWidget(W.QLabel("Capture"))
        row.addWidget(self.pick, 1)
        for text, slot, tip in (("Refresh", self.refresh, "Look for new captures"),
                                ("Open...", self._open_dialog, "A capture in another folder")):
            row.addWidget(self._button(text, slot, tip))
        row.addSpacing(14)
        row.addWidget(W.QLabel("Coil"))
        row.addWidget(self.coil_box)
        row.addSpacing(14)
        row.addWidget(W.QLabel("Spark length (inch)"))
        row.addWidget(self.length_edit)
        row.addSpacing(14)
        self.ref_button = self._button("Keep for comparison", self._keep, "Keeps these curves as dotted lines, to compare the next capture with")
        self.ref_button.setCheckable(True)
        self.export_button = self._button("Export", self.export, "Saves analysis.csv, analysis.json and analysis.png in the folder of the capture")
        row.addWidget(self.ref_button)
        row.addWidget(self.export_button)

        middle = W.QSplitter(Qt.Horizontal)
        outer.addWidget(middle, 1)
        self.grid_widget = W.QWidget()
        grid = W.QGridLayout(self.grid_widget)
        grid.setContentsMargins(0, 0, 0, 0)
        grid.setSpacing(6)
        self.panels = {}
        for n, (key, title, unit, digits) in enumerate((
                ("drive", "Drive", "V", 0), ("amps", "Primary current", "A peak", 0), ("freq", "Frequency", "kHz", 1),
                ("top", "Top voltage", "kV peak", 1), ("power", "Power", "kW", 1), ("length", "Spark length", "inch", 0),
                ("sec", "Secondary current", "A peak", 2), ("spark", "Spark resistance", "k\u03a9", 1), ("flux", "Core flux", "mT", 0),
                ("lead", "Turn-on ahead of zero current", "nS", 0), ("energy", "Energy", "J", 0),
                ("law", "Power against length", "kW", 1))):
            p = self.panels[key] = Panel(title, unit, digits)
            grid.addWidget(p, n // 3, n % 3)
            if key != "law":
                p.moved.connect(self._cursor)
                if key != "drive":
                    p.setXLink(self.panels["drive"])
            if n >= 9:
                p.setLabel("bottom", "Spark length (inch)" if key == "law" else "Time since the start of the ramp (mS)")
        scroll = W.QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(W.QFrame.NoFrame)
        scroll.setWidget(self.grid_widget)
        middle.addWidget(scroll)

        tabs = W.QTabWidget()
        tabs.setMinimumWidth(330)
        side = W.QWidget()
        v = W.QVBoxLayout(side)
        self.table = W.QTableWidget(0, 2)
        self.table.horizontalHeader().hide()
        self.table.verticalHeader().hide()
        self.table.setShowGrid(False)
        self.table.setEditTriggers(W.QAbstractItemView.NoEditTriggers)
        self.table.setSelectionMode(W.QAbstractItemView.ContiguousSelection)
        self.table.verticalHeader().setDefaultSectionSize(23)
        self.table.horizontalHeader().setSectionResizeMode(0, W.QHeaderView.ResizeToContents)
        self.table.horizontalHeader().setStretchLastSection(True)
        v.addWidget(self.table, 1)
        self.notes = W.QLabel("")
        self.notes.setWordWrap(True)
        self.notes.setTextInteractionFlags(Qt.TextSelectableByMouse)
        v.addWidget(self.notes)
        tabs.addTab(side, "Results")
        tabs.addTab(self._build_coil(), "Coil and channels")
        middle.addWidget(tabs)
        middle.setStretchFactor(0, 1)
        middle.setSizes([1200, 360])
        self._fill_coils(self.config.get("analysis_coil"))
        self._buttons()
        self.statusBar().showMessage("Choose a capture of a whole ramp")

    def _build_coil(self):
        page = W.QWidget()
        form = W.QGridLayout(page)
        self.fields = {}
        for n, (key, unit, _, text) in enumerate(A.FIELDS):
            edit = W.QLineEdit()
            edit.setToolTip(text)
            edit.editingFinished.connect(self._coil_edited)
            label = W.QLabel({"lp": "Primary L", "lx": "Lead L", "ls": "Secondary L", "leak": "Leakage L", "k": "Coupling k",
                              "cp": "Tank capacitor", "rp": "Primary R", "rs": "Secondary R", "cs": "Secondary C",
                              "c0": "Spark C at start", "cpm": "Spark C per length", "delay": "Current probe delay",
                              "np": "Core: turns", "ae": "Core: area", "share": "Core: leakage share"}[key])
            label.setToolTip(text)
            form.addWidget(label, n, 0)
            form.addWidget(edit, n, 1)
            form.addWidget(W.QLabel(unit), n, 2)
            self.fields[key] = edit
        n = len(A.FIELDS)
        self.coil_note = W.QLabel("")
        self.coil_note.setWordWrap(True)
        self.coil_note.setStyleSheet(f"color: {DIM};")
        form.addWidget(self.coil_note, n, 0, 1, 3)
        self.new_name = W.QLineEdit(placeholderText="Name for a new coil")
        form.addWidget(self.new_name, n + 1, 0, 1, 2)
        form.addWidget(self._button("Save as new", self._new_coil, "Copies the values above to a new coil"), n + 1, 2)
        self.channel_boxes = {}
        for k, (role, text) in enumerate((("volts", "Drive voltage on"), ("amps", "Primary current on"), ("sec", "Secondary current on"))):
            box = self.channel_boxes[role] = W.QComboBox()
            box.activated.connect(lambda _i: self._channels_changed())
            form.addWidget(W.QLabel(text), n + 2 + k, 0)
            form.addWidget(box, n + 2 + k, 1, 1, 2)
        form.setRowStretch(n + 6, 1)
        return page

    def _button(self, text, slot, tip=""):
        b = W.QPushButton(text)
        b.setToolTip(tip)
        b.clicked.connect(lambda _=False: slot())
        return b

    def _buttons(self):
        self.export_button.setEnabled(self.result is not None and not self.busy)
        self.ref_button.setEnabled(self.result is not None or self.reference is not None)

    def error(self, text):
        self.statusBar().showMessage(text)
        self.statusBar().setStyleSheet(f"color: {AMBER};")

    def info(self, text):
        self.statusBar().setStyleSheet("")
        self.statusBar().showMessage(text)

    # coils --------------------------------------------------------------

    def _fill_coils(self, name=None):
        self.coil_box.clear()
        self.coil_box.addItems(list(self.coils))
        self.coil_box.setCurrentIndex(max(0, self.coil_box.findText(name or "")))
        self._show_coil()

    def coil(self):
        return self.coils[self.coil_box.currentText()]

    def _show_coil(self):
        for key, edit in self.fields.items():
            edit.setText(f"{self.coil().get(key, 0):g}")
        try:
            c = A.coil_si(self.coil())
            f = A.resonances(c)
            self.coil_note.setText("Without spark it resonates at " + " and ".join(f"{x / 1e3:.0f}" for x in f) + " kHz. "
                                   "Changes are kept for this coil.")
        except A.AnalysisError as e:
            self.coil_note.setText(str(e))

    def _coil_picked(self):
        self.config["analysis_coil"] = self.coil_box.currentText()
        self._save_config()
        self._show_coil()
        self._calculate()

    def _coil_edited(self):
        coil = dict(self.coil())
        for key, edit in self.fields.items():
            try:
                value = float(edit.text().replace(",", "."))
                if not np.isfinite(value) or (value < 0 and key != "delay"):
                    raise ValueError
                coil[key] = value
            except ValueError:
                self.error(f"'{edit.text()}' is not a value for {key}")
                edit.setText(f"{self.coil().get(key, 0):g}")
                return
        if coil == self.coil():
            return
        self.coils[self.coil_box.currentText()] = coil
        self._store()
        self._show_coil()
        self._calculate()

    def _store(self):
        try:
            A.save_coils(self.coils)
        except OSError as e:
            self.error(f"Could not save the coil: {e}")

    def _new_coil(self):
        name = self.new_name.text().strip()
        if not name or name in self.coils:
            self.error("Type a name that isn't in use yet")
            return
        self.coils[name] = dict(self.coil())
        self._store()
        self.new_name.clear()
        self._fill_coils(name)
        self._coil_picked()

    # captures -----------------------------------------------------------

    def refresh(self):
        found = []
        for path in self.log_root.glob("*/scope/**/capture.npz"):
            try:
                found.append((path.stat().st_mtime, path.parent))
            except OSError:
                pass
        for path in self.log_root.glob("scope_*/**/capture.npz"):
            try:
                found.append((path.stat().st_mtime, path.parent))
            except OSError:
                pass
        found.sort(reverse=True)
        current = self.capture.folder if self.capture else None
        self.pick.clear()
        for when, folder in found[:LOOK_BACK]:
            try:
                label = json.loads((folder / "meta.json").read_text(encoding="utf-8")).get("label") or "no label"
            except (OSError, ValueError, AttributeError):
                label = folder.name
            text = QtCore.QDateTime.fromSecsSinceEpoch(int(when)).toString("yyyy-MM-dd HH:mm")
            self.pick.addItem(f"{text}   {label}", str(folder))
        self._select(current)

    def _select(self, folder):
        i = self.pick.findData(str(folder)) if folder else -1
        self.pick.setCurrentIndex(i)
        if i < 0:
            self.pick.setPlaceholderText(Path(folder).name if folder else "Choose a capture")

    def _open_dialog(self):
        # not the one of Windows, and not modal: Esc has to keep stopping the coil
        self.dialog = W.QFileDialog(self, "Open a capture", str(self.log_root), "Scope capture (capture.npz)")
        self.dialog.setOption(W.QFileDialog.DontUseNativeDialog)
        self.dialog.setModal(False)
        self.dialog.fileSelected.connect(lambda path: self.open_folder(Path(path).parent))
        self.dialog.show()

    def open_folder(self, folder):
        if not folder:
            return
        self.job += 1
        job = self.job
        self.busy = True
        self._buttons()
        self.info(f"Reading {Path(folder).name}...")

        def work():
            try:
                capture = A.Capture(folder)
                channels = capture.guess_channels()
                ph = A.phasors(capture, *channels, progress=lambda x: self.sig_progress.emit(job, x))
                self.sig_done.emit(job, (capture, channels, ph, None))
            except A.AnalysisError as e:
                self.sig_done.emit(job, (None, None, None, str(e)))
            except Exception as e:
                self.sig_done.emit(job, (None, None, None, f"Could not analyse this capture: {type(e).__name__}: {e}"))

        threading.Thread(target=work, daemon=True, name="analysis").start()

    def captured(self, folder):
        """The scope just made a new one"""
        if self.isVisible():
            self.open_folder(folder)
            QtCore.QTimer.singleShot(0, self.refresh)
            # over Bluetooth the UD3's recording can arrive after the capture
            QtCore.QTimer.singleShot(6000, lambda: self._again(folder))

    def _again(self, folder):
        if self.capture and self.capture.folder == Path(folder) and self.capture.pulse is None and not self.busy:
            self.open_folder(folder)

    def _channels_changed(self):
        if not self.capture or self._filling:
            return
        self.job += 1
        job, capture = self.job, self.capture
        channels = tuple(self.channel_boxes[r].currentData() for r in ("volts", "amps", "sec"))
        self.busy = True
        self._buttons()

        def work():
            try:
                self.sig_done.emit(job, (capture, channels, A.phasors(capture, *channels), None))
            except Exception as e:
                self.sig_done.emit(job, (None, None, None, str(e)))

        threading.Thread(target=work, daemon=True, name="analysis").start()

    def _progress(self, job, x):
        if job == self.job:
            self.info(f"Analysing... {x * 100:.0f}%")

    def _done(self, job, data):
        if job != self.job:
            return              # something else was chosen in the meantime
        self.busy = False
        capture, channels, ph, problem = data
        if problem:
            self.error(problem)
            self._select(self.capture.folder if self.capture else None)
            self._buttons()
            return
        new = self.capture is None or self.capture.folder != capture.folder
        self.capture, self.phasors = capture, ph
        self._select(capture.folder)
        self._filling = True
        for role, ch in zip(("volts", "amps", "sec"), channels):
            box = self.channel_boxes[role]
            box.clear()
            box.addItem(NOT_USED, None)
            for name in capture.channels:
                box.addItem(f"{name.upper()}  {capture.names.get(name) or ''}".strip(), name)
            box.setCurrentIndex(max(0, box.findData(ch)))
        self._filling = False
        if new:
            length = self.lengths.get(str(capture.folder)) or self._saved_length(capture) or capture.label_length()
            self.length_edit.setText(f"{length / A.INCH:.0f}" if length else "")
        self._calculate()

    @staticmethod
    def _saved_length(capture):
        try:
            return float(json.loads((capture.folder / "analysis.json").read_text(encoding="utf-8"))["measured_length_m"])
        except (OSError, ValueError, KeyError, TypeError):
            return None

    def _length(self):
        text = self.length_edit.text().strip().rstrip('"').replace(",", ".")
        if not text:
            return None
        try:
            value = float(text)
            if 0 < value < 1000:
                return value * A.INCH
        except ValueError:
            pass
        self.error(f"'{text}' is not a length in inches")
        return None

    def _length_edited(self):
        if self.capture:
            length = self._length()
            if length != self.lengths.get(str(self.capture.folder), 0):
                self.lengths[str(self.capture.folder)] = length
                self._calculate()

    def _calculate(self):
        """Quick, the slow part is done"""
        if not self.capture or self.phasors is None:
            return
        try:
            self.result = A.analyse(self.capture, self.phasors, self.coil(), self._length())
        except A.AnalysisError as e:
            self.error(str(e))
            return
        self.setWindowTitle(f"Ramp analysis - {self.capture.label}")
        self.info(f"{self.capture.label}, {self.capture.folder}")
        self._draw()
        self._buttons()

    def _keep(self):
        self.reference = self.result if self.ref_button.isChecked() else None
        self.ref_button.setText("Drop comparison" if self.reference else "Keep for comparison")
        if self.result:
            self._draw()
        self._buttons()

    # drawing ------------------------------------------------------------

    def _draw(self):
        r, p = self.result, self.panels
        for panel in p.values():
            panel.start()
        ms = lambda a, res: (a - res["zero"]) * 1e3
        x = ms(r["t"], r)
        strike = ms(r["strike_t"], r) if r["strike_t"] is not None else None
        u = r["ud3"] if r["ud3"] and r["ud3"]["same"] else None
        old = self.reference if self.reference is not r else None
        ghost = (lambda key, name, scale: p[key].curve("", DIM, ms(old["t"], old), old[name] * scale, faint=True)
                 if old is not None and old.get(name) is not None else None)
        grow = lambda y: np.where(r["growing"], y, np.nan)
        sure = lambda y: np.where(r["real"], y, np.nan)

        ghost("drive", "drive", 1)
        p["drive"].curve("bus", DIM, x, r["bus"])
        asked = self._asked()
        if asked is not None:
            p["drive"].curve("ramp", TEXT, *asked, dashed=True)
        if u and len(u["drive"]) == len(u["t"]):
            p["drive"].curve("UD3", ORANGE, ms(u["t"], r), u["drive"])
        p["drive"].curve("scope", BLUE, x, r["drive"])

        ghost("amps", "amps", 1)
        if u:
            p["amps"].curve("UD3", ORANGE, ms(u["t"], r), u["amps"])
        p["amps"].curve("scope", BLUE, x, r["amps"])

        ghost("freq", "f", 1e-3)
        p["freq"].curve("", BLUE, x, r["f"] / 1e3)
        ghost("top", "vtop", 1e-3)
        p["top"].curve("", BLUE, x, r["vtop"] / 1e3, band=r["spread"]["vtop"] / 1e3)

        ghost("power", "p_spark", 1e-3)
        p["power"].curve("in", BLUE, x, r["p_in"] / 1e3)
        p["power"].curve("spark", ORANGE, x, r["p_spark"] / 1e3, band=r["spread"]["p_spark"] / 1e3)
        p["power"].curve("coil loss", AQUA, x, (r["p_pri"] + r["p_sec"]) / 1e3)

        ghost("length", "length", 1 / A.INCH)
        cap = r["spread"]["c_spark"] / r["cpm"] / A.INCH if r["cpm"] > 0 else None
        p["length"].curve("", BLUE, x, r["length"] / A.INCH, band=cap)

        ghost("sec", "i2", 1)
        if r["sec"] is not None:
            p["sec"].curve("scope", ORANGE, x, r["sec"])
        p["sec"].curve("calculated", BLUE, x, r["i2"])

        p["spark"].curve("R", BLUE, x, sure(r["r_spark"]) / 1e3, band=r["spread"]["r_spark"] / 1e3)
        p["spark"].curve("Xc", ORANGE, x, sure(r["x_spark"]) / 1e3)

        if r.get("flux") is not None:
            p["flux"].title, p["flux"].unit, p["flux"].digits = "Core flux", "mT peak", 0
            ghost("flux", "flux", 1e3)
            p["flux"].curve("", BLUE, x, r["flux"] * 1e3)
        else:
            p["flux"].title, p["flux"].unit, p["flux"].digits = "Spark capacitance", "pF", 1
            p["flux"].curve("", BLUE, x, sure(r["c_spark"]) * 1e12, band=r["spread"]["c_spark"] * 1e12)

        p["lead"].curve("", BLUE, x, r["lead"] * 1e9)
        p["energy"].curve("in", BLUE, x, r["e_in"])
        p["energy"].curve("spark", ORANGE, x, r["e_spark"])

        law = p["law"]
        until = np.arange(len(x)) <= (r["peak"] if r["peak"] is not None else -1)
        if old is not None and old["peak"] is not None:
            keep = np.arange(len(old["t"])) <= old["peak"]
            law.curve("", DIM, old["length"][keep] / A.INCH, old["p_spark"][keep] / 1e3, faint=True)
        law.curve("", BLUE, r["length"][until] / A.INCH, r["p_spark"][until] / 1e3)
        if r["fit"]:
            l = np.linspace(r["fit"]["from"], r["fit"]["to"], 60)
            law.curve(f"length^{r['fit']['n']:.2f}", TEXT, l / A.INCH, r["fit"]["a"] * l ** r["fit"]["n"] / 1e3, dashed=True)

        f = r["f"][np.isfinite(r["f"])] / 1e3
        for key, panel in p.items():
            top = None
            if key == "spark" and r["real"].any():
                half = r["real"] & (r["length"] > 0.1 * np.nanmax(r["length"]))
                if half.any():
                    top = np.nanpercentile(np.r_[r["r_spark"][half], r["x_spark"][half]], 97) / 1e3 * 1.1
            panel.finish(strike if key != "law" else None, top)
        p["freq"].setYRange(np.percentile(f, 0.5) - 10, np.percentile(f, 99.5) + 15, padding=0)
        lead = r["lead"][np.isfinite(r["lead"])] * 1e9
        if len(lead):
            p["lead"].setYRange(min(0, np.percentile(lead, 1)) - 10, np.percentile(lead, 99) * 1.1 + 10, padding=0)
        p["drive"].setXRange(ms(r["t0"], r), ms(r["t1"], r), padding=0.02)
        size = np.nanmax(r["length"]) / A.INCH if np.isfinite(r["length"]).any() else 10
        law.setXRange(0, size * 1.05, padding=0)
        self._show_table()

    def _asked(self):
        """The ramp as it was sent, in volts: (time, volts)"""
        shot, pulse = self.capture.shot, self.capture.pulse
        if not shot or not shot.get("ramp"):
            return None
        vmax = (pulse or {}).get("ramp_vmax") or (shot.get("settings") or {}).get("ramp_vmax")
        if not vmax:
            return None
        ramp = np.array(shot["ramp"], float) / 255 * vmax
        return np.arange(len(ramp)) * 0.1, ramp

    def _show_table(self):
        rows = A.summary(self.result)
        self.table.setRowCount(len(rows))
        for n, (text, value) in enumerate(rows):
            a, b = W.QTableWidgetItem(text), W.QTableWidgetItem(value)
            a.setForeground(QtGui.QColor(DIM))
            self.table.setItem(n, 0, a)
            self.table.setItem(n, 1, b)
        notes = "<br>".join(f"<span style='color:{AMBER}'>&#9888;</span> {text}" for text in self.result["warnings"])
        self.notes.setText(notes + ("<br><br>" if notes else "") +
                           f"<span style='color:{DIM}'>Top voltage, spark and length are calculated from the coil's values. The shaded "
                           "bands show what a few percent error in those would do.</span>")

    def _cursor(self, x):
        for key, panel in self.panels.items():
            if key != "law":
                panel.show_values(x)

    def export(self):
        if not self.result:
            return
        folder = self.capture.folder
        try:
            A.export_csv(self.result, folder / "analysis.csv")
            (folder / "analysis.json").write_text(json.dumps({
                "label": self.capture.label, "coil": self.coil_box.currentText(), "coil_values": self.coil(),
                "measured_length_m": self._length(), "summary": dict((a.strip(), b) for a, b in A.summary(self.result)),
                "warnings": self.result["warnings"]}, indent=1), encoding="utf-8")
            if not self.grid_widget.grab().save(str(folder / "analysis.png")):
                raise OSError("the picture could not be written")
        except OSError as e:
            self.error(f"Could not export: {e}")
            return
        self.info(f"Saved analysis.csv, analysis.json and analysis.png in {folder}")

    def showEvent(self, event):
        super().showEvent(event)
        if not self.pick.count():
            self.refresh()


def main():
    from ud3_gui import CONFIG_PATH, STYLE      # same looks
    app = W.QApplication(sys.argv)
    app.setStyle("Fusion")
    app.setStyleSheet(STYLE)
    pg.setConfigOptions(antialias=True, foreground=DIM)
    try:
        config = {"analysis_coil": json.loads(CONFIG_PATH.read_text(encoding="utf-8")).get("analysis_coil")}
    except (OSError, ValueError, AttributeError):
        config = {}
    window = AnalysisWindow(config)
    window.show()
    if len(sys.argv) > 1:
        window.open_folder(sys.argv[1])
    sys.exit(app.exec())


if __name__ == "__main__":
    main()
