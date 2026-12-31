"""ui_scope.py - the Scope panel (same as in RectMon): connect to a Rigol DS4000 or DS1000Z over LAN, capture waveforms next to the telemetry log.

All scope I/O runs in one background thread (a capture of a few Mpts takes seconds), so the GUI and a
running sequence never wait for the scope. Requests are queued and done in order.
"""
import json
import os
import queue
import threading
import time

import numpy as np
import pyqtgraph as pg
from PySide6.QtCore import QObject, Qt, Signal
from PySide6.QtGui import QImage
from PySide6.QtWidgets import (
    QCheckBox, QComboBox, QGridLayout, QHBoxLayout, QLabel, QLineEdit, QPushButton, QSpinBox, QVBoxLayout, QWidget,
)

import rigol_scope as S

POINTS = [("Screen", 0), ("Memory (all)", "memory")]
LIVE_PERIOD_S = 0.15            # live view: time between screen reads (the reads themselves take ~0.1 s)
LIVE_CH_REFRESH_S = 2.0         # re-check which channels are on
VDIV = S.VERTICAL_DIVS / 2
TRIG_SOURCES = [("CH1", "CHAN1"), ("CH2", "CHAN2"), ("CH3", "CHAN3"), ("CH4", "CHAN4"), ("EXT", "EXT"),
                ("EXT/5", "EXT5"), ("AC line", "ACL")]
TRIG_SOURCES_1000Z = [s for s in TRIG_SOURCES if s[1].startswith("CHAN")] + [("AC line", "AC")]
TRIG_SLOPES = [("↑ rising", "POS"), ("↓ falling", "NEG"), ("↕ either", "RFAL")]
TRIG_SWEEPS = [("Auto", "AUTO"), ("Normal", "NORM"), ("Single", "SING")]
TRIG_COUPLINGS = [("DC", "DC"), ("AC", "AC"), ("LF reject", "LFR"), ("HF reject", "HFR")]
CH_COLORS = {"ch1": "#F0E442", "ch2": "#56B4E9", "ch3": "#CC79A7", "ch4": "#0072B2"}   # like the scope's colours


class _Worker(QObject):
    status = Signal(str, bool)          # text, connected
    progress = Signal(str)
    done = Signal(dict)
    failed = Signal(str, dict)
    live_data = Signal(dict)            # {"traces": {chN: (t, v)}, "disp": display settings}
    armed = Signal(dict)                # the job of a capture asked for with wait_shot=True: ready for the shot
    disp = Signal(dict)                 # display settings (scale/offset/on per channel, timebase)

    def __init__(self):
        super().__init__()
        self.q = queue.Queue()
        self.cancel = threading.Event()
        self.scope = None
        self.idn = ""
        self.busy = False
        self.live = threading.Event()
        self.disp_now, self._disp_t = None, 0.0
        self._live_fail = 0
        threading.Thread(target=self._loop, daemon=True, name="scope").start()

    def put(self, job):
        self.q.put(job)

    def _loop(self):
        while True:
            if self.live.is_set() and self.scope and self.scope.connected:
                try:
                    job = self.q.get(timeout=LIVE_PERIOD_S)
                except queue.Empty:
                    self._live_read()
                    continue
            else:
                try:
                    job = self.q.get(timeout=0.5)
                except queue.Empty:
                    continue
            if job is None:
                break
            self.busy = True
            self.cancel.clear()
            try:
                getattr(self, "_" + job["op"])(job)
            except S.ScopeError as e:
                self.failed.emit(str(e), job)
                if self.scope and not self.scope.connected and job["op"] != "disconnect":
                    try:                                 # e.g. a timeout closed the socket: reopen it
                        self.scope.connect()
                    except S.ScopeError as e2:
                        self.status.emit(f"disconnected: {e2}", False)
            except Exception as e:                       # keep the thread alive whatever happens
                self.failed.emit(f"{type(e).__name__}: {e}", job)
            finally:
                self.busy = False

    def _live_read(self):
        try:
            if self.disp_now is None or time.time() - self._disp_t > LIVE_CH_REFRESH_S:
                self._refresh({})              # also picks up knob changes made on the scope
            else:
                self.disp_now["trigger"]["status"] = self.scope.trigger_status()
            chans = [int(k[2]) for k in ("ch1", "ch2", "ch3", "ch4") if self.disp_now[k]["on"]]
            if chans:
                self.live_data.emit({"traces": self.scope.read_screen(chans), "disp": self.disp_now})
            self._live_fail = 0
        except S.ScopeError as e:
            self._live_fail += 1
            self.progress.emit(f"live: {e}")
            if self.scope and not self.scope.connected:
                try:
                    self.scope.connect()
                except S.ScopeError as e2:
                    self.live.clear()
                    self.status.emit(f"disconnected: {e2}", False)
            if self._live_fail >= 5:
                self.live.clear()
                self.failed.emit(f"live view stopped after repeated errors: {e}", {"op": "live"})
        except Exception as e:                       # keep the thread alive whatever happens
            self.live.clear()
            self.failed.emit(f"live view stopped: {type(e).__name__}: {e}", {"op": "live"})

    def _connect(self, job):
        if self.scope:
            self.scope.close()
        self.scope = S.RigolScope(job["host"], job["port"], timeout=job.get("timeout", 5.0))
        self.status.emit(f"connecting to {job['host']}:{job['port']}…", False)
        self.scope.connect()
        self.idn = self.scope.idn()
        try:
            self.scope.identify()
        except S.ScopeError:
            self.scope.close()
            self.scope = None
            raise
        try:
            self.scope.drain_errors()
        except S.ScopeError:
            pass
        self.status.emit(self.idn, True)
        self._refresh({})

    def _refresh(self, job):
        self.disp_now = self.scope.display_settings()
        self._disp_t = time.time()
        self.disp.emit(self.disp_now)

    def _set(self, job):
        """job: {"ch": n, "scale"/"offset"/"on": ...} or {"timebase": s/div}."""
        if not self.scope:
            raise S.ScopeError("scope not connected")
        if "ch" in job:
            self.scope.set_channel(job["ch"], job.get("scale"), job.get("offset"), job.get("on"))
        if "timebase" in job or "tb_offset" in job:
            self.scope.set_timebase(job.get("timebase"), job.get("tb_offset"))
        if "trigger" in job:
            self.scope.set_trigger(**job["trigger"])
        if "run" in job:
            {"run": self.scope.run, "stop": self.scope.stop, "single": self.scope.single,
             "force": self.scope.force_trigger}[job["run"]]()
        time.sleep(0.05)
        self._refresh({})

    def _disconnect(self, job):
        if self.scope:
            self.scope.close()
        self.scope = None
        self.status.emit("not connected", False)

    def _capture(self, job):
        if not self.scope:
            raise S.ScopeError("scope not connected")
        if not self.scope.connected:                     # dropped since: try once to reconnect
            self.scope.connect()

        def prog(k, nch, got, n):
            self.progress.emit(f"reading ch {k + 1}/{nch}: {got / 1e6:.2f} / {n / 1e6:.2f} Mpts")

        if job["mode"] == "single":
            self.progress.emit(f"armed '{job['label']}' - waiting for trigger…")
        else:
            self.progress.emit(f"capturing '{job['label']}'…")
        os.makedirs(job["folder"], exist_ok=True)
        res = S.capture(self.scope, job["folder"], job["label"], mode=job["mode"], points=job["points"] or None,
                        screenshot=job["screenshot"], timeout_s=job["timeout"], extra_meta=job.get("meta"),
                        progress=prog, should_stop=self.cancel.is_set, data=job.get("data", True),
                        on_armed=(lambda: self.armed.emit(job)) if job.get("wait_shot") else None)
        res["shot"] = job.get("shot")
        res["source"] = job.get("source", "")
        self.done.emit(res)

    def stop(self):
        self.cancel.set()
        self.q.put(None)


class ScopePanel(QWidget):
    """cfg: the app config dict (keys scope_host, scope_port, scope_points, scope_screenshot).
    folder() -> where captures go; log(text) writes an EV line to the telemetry log;
    snapshot() -> {uid: {field: value}} latest telemetry, saved in each capture's meta.json."""
    armed = Signal(dict)                # see request(wait_shot=True)
    captured = Signal(dict)
    capture_failed = Signal(str, dict)

    def __init__(self, cfg, folder, log, snapshot, save_cfg, parent=None):
        super().__init__(parent)
        self.cfg, self._folder, self._log, self._snapshot, self._save_cfg = cfg, folder, log, snapshot, save_cfg
        self.connected = False
        self.last_dir = None
        self.n_capt = 0
        self.w = _Worker()
        self.w.status.connect(self._on_status)
        self.w.progress.connect(self._on_progress)
        self.w.done.connect(self._on_done)
        self.w.failed.connect(self._on_failed)
        self.w.live_data.connect(self._on_live)
        self.w.disp.connect(self._on_disp)
        self.w.armed.connect(self.armed)
        self.w.armed.connect(lambda job: self._on_progress(f"armed '{job['label']}', firing"))
        self._live_curves = {}
        self._live_t_draw = 0.0
        self.disp_now = None
        self._shown = {}                    # what the plot shows now: {chN: (t, v)} in real units, for the readout
        self._shown_units = {}
        self._lvl_line = None
        self._ch_names = dict(cfg.get("scope_ch_names", {}))
        self._model = ""                    # e.g. DS4014; channel names are remembered per scope

        v = QVBoxLayout(self)
        r = QHBoxLayout()
        r.addWidget(QLabel("IP"))
        self.host = QComboBox()             # remembers every scope that has connected
        self.host.setEditable(True)
        self.host.setInsertPolicy(QComboBox.InsertPolicy.NoInsert)
        self.host.lineEdit().setPlaceholderText("scope IP (Utility > IO Setting > LAN)")
        self._fill_hosts()
        self.host.activated.connect(self._host_picked)
        self.host.lineEdit().returnPressed.connect(self._connect_clicked)
        r.addWidget(self.host, 1)
        r.addWidget(QLabel("port"))
        self.port = QSpinBox()
        self.port.setRange(1, 65535)
        self.port.setValue(int(cfg.get("scope_port", S.DEFAULT_PORT)))
        r.addWidget(self.port)
        self.b_conn = QPushButton("Connect")
        self.b_conn.clicked.connect(self._connect_clicked)
        r.addWidget(self.b_conn)
        v.addLayout(r)
        self.idn_lbl = QLabel("not connected")
        v.addWidget(self.idn_lbl)

        r = QHBoxLayout()
        r.addWidget(QLabel("Record"))
        self.points = QComboBox()
        for text, n in POINTS:
            self.points.addItem(text, n)
        i = self.points.findData(cfg.get("scope_points", 0))
        self.points.setCurrentIndex(max(i, 0))
        self.points.setToolTip("Screen: the displayed trace (DS4000: 1400 points, DS1000Z: 1200), fast.\n"
                               "Memory: the whole acquisition memory - set its size on the scope (Acquire > Mem Depth,\n"
                               "e.g. 70 k). The scope is stopped for the read; 'Capture now' restarts it afterwards.")
        self.points.currentIndexChanged.connect(self._opts_changed)
        r.addWidget(self.points)
        self.shot = QCheckBox("Screenshot")
        self.shot.setChecked(bool(cfg.get("scope_screenshot", True)))
        self.shot.toggled.connect(self._opts_changed)
        r.addWidget(self.shot)
        self.live_cb = QCheckBox("Live")
        self.live_cb.setToolTip("Show the scope's traces here a few times a second (nothing is saved).\n"
                                "Captures still work while it's on.")
        self.live_cb.toggled.connect(self._live_toggled)
        r.addWidget(self.live_cb)
        r.addStretch(1)
        v.addLayout(r)

        r = QHBoxLayout()
        self.label = QLineEdit()
        self.label.setPlaceholderText("label (optional), e.g. 100A_step")
        r.addWidget(self.label, 1)
        self.b_now = QPushButton("Capture now")
        self.b_now.setToolTip("Save what the scope has now")
        self.b_now.clicked.connect(lambda: self.request("now", self.label.text(), source="manual"))
        self.b_single = QPushButton("Single + capture")
        self.b_single.setToolTip("Arm the scope (SINGLE) and save the capture when it triggers")
        self.b_single.clicked.connect(lambda: self.request("single", self.label.text(), source="manual"))
        self.b_cancel = QPushButton("Cancel")
        self.b_cancel.setToolTip("Stop waiting for a trigger")
        self.b_cancel.clicked.connect(self.w.cancel.set)
        for b in (self.b_now, self.b_single, self.b_cancel):
            r.addWidget(b)
        v.addLayout(r)

        self.state_lbl = QLabel("")
        self.state_lbl.setWordWrap(True)
        v.addWidget(self.state_lbl)

        # channel controls: these change the scope itself (read back after each change)
        g = QGridLayout()
        g.setHorizontalSpacing(4)
        g.setVerticalSpacing(1)
        self.ch_ui = {}
        for i, ch in enumerate((1, 2, 3, 4)):
            k = f"ch{ch}"
            on = QCheckBox(f"CH{ch}")
            on.setStyleSheet(f"QCheckBox{{color:{CH_COLORS[k]}; font-weight:bold}}")
            on.setToolTip("Channel on/off (on the scope)")
            on.clicked.connect(lambda val, ch=ch: self._set(ch=ch, on=bool(val)))
            sc = QLabel("-")
            sc.setMinimumWidth(80)
            b_sd = self._small("−", "Smaller V/div: trace bigger (1-2-5 steps)", lambda _=0, ch=ch: self._scale_step(ch, False))
            b_su = self._small("+", "Larger V/div: trace smaller", lambda _=0, ch=ch: self._scale_step(ch, True))
            of = QLabel("-")
            of.setMinimumWidth(90)
            b_od = self._small("▼", "Move the trace down half a division", lambda _=0, ch=ch: self._offset_step(ch, -0.5))
            b_ou = self._small("▲", "Move the trace up half a division", lambda _=0, ch=ch: self._offset_step(ch, 0.5))
            b_o0 = self._small("0", "Offset to zero", lambda _=0, ch=ch: self._set(ch=ch, offset=0.0))
            nm = QLineEdit(self.cfg.get("scope_ch_names", {}).get(k, ""))
            nm.setPlaceholderText("name")
            nm.setMaximumWidth(140)
            nm.setToolTip("What this channel measures - shown on the plot and saved with each capture")
            nm.editingFinished.connect(self._names_changed)
            for j, wdg in enumerate((on, nm, b_sd, sc, b_su, QLabel("  offset"), b_od, of, b_ou, b_o0)):
                g.addWidget(wdg, i, j)
            self.ch_ui[k] = {"on": on, "name": nm, "scale": sc, "offset": of, "buttons": (b_sd, b_su, b_od, b_ou, b_o0)}
        i = 4
        g.addWidget(QLabel("Time"), i, 0)
        self.tb_lbl = QLabel("-")
        b_td = self._small("−", "Faster timebase (less time on screen)", lambda _=0: self._tb_step(False))
        b_tu = self._small("+", "Slower timebase (more time on screen)", lambda _=0: self._tb_step(True))
        g.addWidget(b_td, i, 2)
        g.addWidget(self.tb_lbl, i, 3)
        g.addWidget(b_tu, i, 4)
        b_pl = self._small("◀", "Move the trigger point left one division (more time after it)",
                           lambda _=0: self._tpos_step(1))
        b_pr = self._small("▶", "Move the trigger point right one division (more time before it)",
                           lambda _=0: self._tpos_step(-1))
        b_p0 = self._small("0", "Trigger point to the centre", lambda _=0: self._set(tb_offset=0.0))
        self.tpos_lbl = QLabel("-")
        g.addWidget(QLabel("  trig pos"), i, 5)
        g.addWidget(b_pl, i, 6)
        g.addWidget(self.tpos_lbl, i, 7)
        g.addWidget(b_pr, i, 8)
        g.addWidget(b_p0, i, 9)
        self.tb_buttons = (b_td, b_tu, b_pl, b_pr, b_p0)

        # trigger (edge)
        i = 5
        g.addWidget(QLabel("Trig"), i, 0)
        self.trig_src = QComboBox()
        for text, val in TRIG_SOURCES:
            self.trig_src.addItem(text, val)
        self.trig_src.setToolTip("Trigger source")
        self.trig_src.activated.connect(lambda _=0: self._set(trigger={"source": self.trig_src.currentData()}))
        g.addWidget(self.trig_src, i, 1)
        b_ld = self._small("▼", "Trigger level down 0.2 division", lambda _=0: self._level_step(-0.2))
        b_lu = self._small("▲", "Trigger level up 0.2 division", lambda _=0: self._level_step(0.2))
        self.trig_lvl = QLineEdit()
        self.trig_lvl.setMaximumWidth(80)
        self.trig_lvl.setToolTip("Trigger level in the source channel's units (type a number, Enter)")
        self.trig_lvl.editingFinished.connect(self._level_typed)
        g.addWidget(b_ld, i, 2)
        g.addWidget(self.trig_lvl, i, 3)
        g.addWidget(b_lu, i, 4)
        self.trig_slope = QComboBox()
        for text, val in TRIG_SLOPES:
            self.trig_slope.addItem(text, val)
        self.trig_slope.activated.connect(lambda _=0: self._set(trigger={"slope": self.trig_slope.currentData()}))
        g.addWidget(self.trig_slope, i, 5)
        self.trig_sweep = QComboBox()
        for text, val in TRIG_SWEEPS:
            self.trig_sweep.addItem(text, val)
        self.trig_sweep.setToolTip("Auto: free-runs without a trigger. Normal: waits for triggers. Single: one capture")
        self.trig_sweep.activated.connect(lambda _=0: self._set(trigger={"sweep": self.trig_sweep.currentData()}))
        g.addWidget(self.trig_sweep, i, 6, 1, 2)
        self.trig_coup = QComboBox()
        for text, val in TRIG_COUPLINGS:
            self.trig_coup.addItem(text, val)
        self.trig_coup.setToolTip("Trigger coupling. HF reject ignores PWM ripple when triggering on a line waveform")
        self.trig_coup.activated.connect(lambda _=0: self._set(trigger={"coupling": self.trig_coup.currentData()}))
        g.addWidget(self.trig_coup, i, 8, 1, 2)
        i = 6
        b_run = QPushButton("Run")
        b_run.clicked.connect(lambda: self._set(run="run"))
        b_stop = QPushButton("Stop")
        b_stop.clicked.connect(lambda: self._set(run="stop"))
        b_sing = QPushButton("Single")
        b_sing.setToolTip("Arm one capture (doesn't save it: use 'Single + capture' for that)")
        b_sing.clicked.connect(lambda: self._set(run="single"))
        b_force = QPushButton("Force")
        b_force.setToolTip("Trigger now")
        b_force.clicked.connect(lambda: self._set(run="force"))
        self.trig_status = QLabel("")
        self.trig_status.setMinimumWidth(70)
        rr = QHBoxLayout()
        for b in (b_run, b_stop, b_sing, b_force):
            rr.addWidget(b)
        rr.addWidget(self.trig_status)
        rr.addStretch(1)
        g.addLayout(rr, i, 0, 1, 10)
        self.trig_widgets = (self.trig_src, b_ld, self.trig_lvl, b_lu, self.trig_slope, self.trig_sweep, self.trig_coup,
                             b_run, b_stop, b_sing, b_force)
        i = 7
        self.scope_scale = QCheckBox("Draw like the scope screen")
        self.scope_scale.setChecked(bool(cfg.get("scope_screen_scale", True)))
        self.scope_scale.setToolTip("On: each channel drawn with its own V/div and offset, axis in divisions.\n"
                                    "Off: all channels in their real units on one axis.")
        self.scope_scale.toggled.connect(self._scale_mode_changed)
        g.addWidget(self.scope_scale, i, 0, 1, 10)
        g.setColumnStretch(10, 1)
        v.addLayout(g)

        self.plot = pg.PlotWidget()
        pi = self.plot.getPlotItem()
        pi.showGrid(x=True, y=True, alpha=0.25)
        pi.setLabel("bottom", "time from trigger", units="s")
        pi.addLegend(offset=(5, 5))
        pi.setDownsampling(auto=True, mode="peak")
        pi.setClipToView(True)
        self.plot.setMinimumHeight(160)
        v.addWidget(self.plot, 1)
        self.readout = QLabel(" ")
        self.readout.setToolTip("Values under the mouse pointer, in real units")
        v.addWidget(self.readout)
        self.plot.scene().sigMouseMoved.connect(self._mouse_moved)

        r = QHBoxLayout()
        self.dir_lbl = QLabel("")
        r.addWidget(self.dir_lbl, 1)
        b = QPushButton("Open folder")
        b.clicked.connect(self._open_folder)
        r.addWidget(b)
        v.addLayout(r)
        self._update_buttons()
        if self._host_ip():
            self._connect_clicked()                 # reconnect to the last scope at start-up (in the background)

    # ------------------------------------------------------------ public
    def is_connected(self):
        return self.connected

    def is_busy(self):
        return self.w.busy or not self.w.q.empty()

    def cancel(self):
        self.w.cancel.set()

    def request(self, mode, label="", points=-1, timeout=30.0, source="manual", png_only=False, run=None,
                wait_shot=False, shot=None, extra=None):
        """mode 'now' or 'single'. points -1: use the panel setting; 0/None: screen.
        png_only: save the scope's screenshot (and meta.json) without reading the waveforms.
        wait_shot: emit armed(job) when the scope is ready for the trigger. shot, extra: passed through / saved in meta.
        run: a script run's tag - all its captures go into one folder  <scope folder>/run_<tag>/ ."""
        if not self.connected:
            self._log(f"scope: not connected - '{label}' not captured")
            self.state_lbl.setText("not connected")
            return
        if points == -1:
            points = self.points.currentData()
        if self.w.busy or not self.w.q.empty():
            self._log(f"scope: busy with the previous capture - '{label}' queued, it will run after that")
        meta = {"source": source, "telemetry_log": "", "units_now": {}, "channel_names": self._names()}
        try:
            meta["units_now"] = self._snapshot()
        except Exception:
            pass
        meta.update(extra or {})
        folder = self._folder()
        if run:
            folder = os.path.join(folder, f"run_{S.safe_label(run)}")
            meta["run"] = run
        top = self._folder()
        meta["telemetry_log"] = os.path.basename(top[:-len("_scope")]) + ".csv" if top.endswith("_scope") else ""
        self.w.put({"op": "capture", "mode": mode, "label": label, "points": points or 0,
                    "screenshot": True if png_only else self.shot.isChecked(), "timeout": timeout,
                    "folder": folder, "meta": meta, "source": source, "data": not png_only,
                    "wait_shot": wait_shot, "shot": shot})
        if mode == "single":
            self._log(f"scope: arm '{label}' ({source})")

    def request_from_script(self, req_text):
        """JSON from the sequencer: action arm|now, label, points ("panel" = panel setting, None = screen,
        "memory", or a number), timeout."""
        r = json.loads(req_text)
        pts = -1 if r["points"] == "panel" else (r["points"] or 0)
        self.request("single" if r["action"] == "arm" else "now", r["label"], points=pts,
                     timeout=r["timeout"], source=f"script line {r['line']}", png_only=r.get("png", False),
                     run=r.get("run"))

    def shutdown(self):
        self.w.live.clear()
        self.w.stop()
        if self.w.scope:
            self.w.scope.close()

    # ------------------------------------------------------------ internals
    def _connect_clicked(self):
        if self.connected:
            self.w.put({"op": "disconnect"})
            return
        host = self._host_ip()
        if not host:
            self.idn_lbl.setText("enter the scope's IP address")
            return
        self.cfg["scope_host"] = host
        self.cfg["scope_port"] = self.port.value()
        self._save_cfg()
        self.w.put({"op": "connect", "host": host, "port": self.port.value()})

    # ---- remembered scopes: cfg["scope_recent"] = {ip: {"model": "DS4014", "names": {...}}}
    def _fill_hosts(self):
        recent = self.cfg.setdefault("scope_recent", {})
        current = self.cfg.get("scope_host", "")
        self.host.clear()
        for ip, info in recent.items():
            self.host.addItem(f"{ip}  {info.get('model', '')}".strip(), ip)
        i = self.host.findData(current)
        self.host.setCurrentIndex(i)
        if i < 0:
            self.host.setEditText(current)

    def _host_ip(self):
        return (self.host.currentText().split() or [""])[0]

    def _host_picked(self, _i):
        if self.connected and self._host_ip() != self.cfg.get("scope_host"):
            self.w.put({"op": "disconnect"})
            self.connected = False
        self._connect_clicked()

    def _remember_scope(self, idn):
        ip = self.cfg.get("scope_host", "")
        self._model = S.model_name(idn)
        recent = self.cfg.setdefault("scope_recent", {})
        entry = recent.setdefault(ip, {"names": dict(self.cfg.get("scope_ch_names", {}))})
        entry["model"] = self._model
        self.cfg["scope_ch_names"] = self._ch_names = dict(entry["names"])
        for k, u in self.ch_ui.items():
            u["name"].setText(self._ch_names.get(k, ""))
        sources = TRIG_SOURCES_1000Z if self._model.startswith(("DS1", "MSO1")) else TRIG_SOURCES
        self.trig_src.clear()
        for text, val in sources:
            self.trig_src.addItem(text, val)
        self._live_curves = {}
        self._fill_hosts()
        self._save_cfg()

    def _opts_changed(self, *_):
        self.cfg["scope_points"] = self.points.currentData()
        self.cfg["scope_screenshot"] = self.shot.isChecked()
        self._save_cfg()

    def _on_status(self, text, connected):
        was = self.connected
        self.connected = connected
        self.idn_lbl.setText(text)
        self.idn_lbl.setStyleSheet("color:#009E73" if connected else "")
        if connected and not was:
            self._remember_scope(text)
            self._log(f"scope: connected {text}")
        self._update_buttons()

    def _on_progress(self, text):
        self.state_lbl.setText(text)
        self.state_lbl.setStyleSheet("")

    def _on_done(self, res):
        d = res["dir"]
        bmp = res.get("bmp") or os.path.join(d, "screen.bmp")
        if os.path.exists(bmp):
            img = QImage(bmp)
            if not img.isNull() and img.save(bmp[:-4] + ".png" if res.get("bmp") else os.path.join(d, "screen.png")):
                os.remove(bmp)
        self.last_dir = d
        self.n_capt += 1
        if res.get("png_only"):
            txt = f"saved {os.path.basename(d)}\\{os.path.basename(bmp)[:-4]}.png"
        else:
            txt = f"saved {os.path.basename(d)}: {', '.join(res['channels'])}, {res['points']} pts"
        self.state_lbl.setText(txt)
        self.state_lbl.setStyleSheet("color:#009E73")
        self.dir_lbl.setText(d)
        self._log(f"scope: {txt}  [{res.get('source', '')}]  trig {time.strftime('%H:%M:%S', time.localtime(res['t_trig']))}"
                  f".{int(res['t_trig'] % 1 * 1000):03d}")
        self.captured.emit(res)
        if not self.live_cb.isChecked() and not res.get("png_only"):   # live: keep showing live traces
            self._draw(d)

    def _on_failed(self, msg, job):
        what = job.get("op", "")
        if what == "capture":
            what = f"capture '{job.get('label', '')}'"
        self.state_lbl.setText(f"{what} failed: {msg}")
        self.state_lbl.setStyleSheet("color:#ff5555")
        if job.get("op") == "live":
            self.live_cb.setChecked(False)
        if job.get("op") == "connect":
            self.idn_lbl.setText(f"can't connect: {msg}")
        self._log(f"scope: {what} failed: {msg}")
        if job.get("op") == "capture":
            self.capture_failed.emit(msg, job)
        self._update_buttons()

    def _live_toggled(self, on):
        if on:
            self._live_curves = {}
            self.w.live.set()
        else:
            self.w.live.clear()

    # ---- channel controls
    def _small(self, text, tip, fn):
        b = QPushButton(text)
        b.setFixedWidth(26)
        b.setStyleSheet("padding: 2px")
        b.setToolTip(tip)
        b.clicked.connect(fn)
        return b

    def _set(self, **job):
        if self.connected:
            self.w.put({"op": "set", **job})

    def _scale_step(self, ch, up):
        c = (self.disp_now or {}).get(f"ch{ch}")
        if c and c["scale"] > 0:
            self._set(ch=ch, scale=S.step_125(c["scale"], up, c["probe"] or 1.0))

    def _offset_step(self, ch, divs):
        c = (self.disp_now or {}).get(f"ch{ch}")
        if c:
            self._set(ch=ch, offset=c["offset"] + divs * c["scale"])

    def _tb_step(self, up):
        if self.disp_now:
            self._set(timebase=S.step_125(self.disp_now["timebase"], up))

    def _tpos_step(self, divs):
        if self.disp_now:
            self._set(tb_offset=self.disp_now["tb_offset"] + divs * self.disp_now["timebase"])

    def _src_channel(self):
        d = self.disp_now or {}
        src = d.get("trigger", {}).get("source", "")
        return d.get("ch" + src[4:]) if src.startswith("CHAN") else None

    def _level_step(self, divs):
        if not self.disp_now:
            return
        c = self._src_channel()
        step = c["scale"] if c else 0.5           # EXT/AC line: 0.5 V per "division"
        self._set(trigger={"level": self.disp_now["trigger"]["level"] + divs * step})

    def _level_typed(self):
        try:
            v = float(self.trig_lvl.text().replace(",", ".").split()[0])
        except (ValueError, IndexError):
            return
        if self.disp_now and abs(v - self.disp_now["trigger"]["level"]) > 1e-12:
            self._set(trigger={"level": v})

    def _show_trigger(self, t):
        for combo, key in ((self.trig_src, "source"), (self.trig_slope, "slope"), (self.trig_sweep, "sweep"),
                           (self.trig_coup, "coupling")):
            val = t.get(key, "")
            i = combo.findData(val)
            if i < 0:                         # long/short SCPI forms: match on the first 3 letters
                i = next((n for n in range(combo.count()) if str(combo.itemData(n))[:3] == val[:3]), -1)
            combo.setCurrentIndex(i)
        if not self.trig_lvl.hasFocus():
            self.trig_lvl.setText(f"{t.get('level', 0):.4g}")
        self._show_status(t.get("status", ""), t.get("mode", "EDGE"))

    def _show_status(self, st, mode="EDGE"):
        col = {"TD": "#009E73", "WAIT": "#E69F00", "STOP": "#ff5555", "AUTO": "#56B4E9", "RUN": "#56B4E9"}
        st = st.upper()
        txt = {"TD": "triggered", "WAIT": "waiting", "STOP": "stopped", "AUTO": "auto (no trigger)",
               "RUN": "running"}.get(st, st)
        if mode and not mode.startswith("EDG"):
            txt += f"  (trigger mode {mode}: set to EDGE by changing source/slope/level)"
        self.trig_status.setText(txt)
        self.trig_status.setStyleSheet(f"color:{col.get(st, '')}; font-weight:bold")

    def _on_disp(self, d):
        self.disp_now = d
        for k, u in self.ch_ui.items():
            c = d[k]
            unit = S.UNIT_SYMBOL.get(c["units"].upper(), c["units"])
            u["on"].setChecked(c["on"])
            u["scale"].setText(S.fmt_si(c["scale"], unit + "/div"))
            u["offset"].setText(S.fmt_si(c["offset"], unit))
        self.tb_lbl.setText(S.fmt_si(d["timebase"], "s/div"))
        self.tpos_lbl.setText(S.fmt_si(d["tb_offset"], "s"))
        self._show_trigger(d["trigger"])

    def _names(self):
        return {k: u["name"].text().strip() for k, u in self.ch_ui.items()}

    def _names_changed(self):
        self.cfg["scope_ch_names"] = self._names()
        entry = self.cfg.get("scope_recent", {}).get(self.cfg.get("scope_host", ""))
        if entry is not None:
            entry["names"] = dict(self.cfg["scope_ch_names"])
        self._save_cfg()
        self._ch_names = self.cfg["scope_ch_names"]
        self._live_curves = {}                  # rebuild the legend
        if not self.live_cb.isChecked() and self.last_dir:
            self._draw(self.last_dir)

    def _scale_mode_changed(self, on):
        self.cfg["scope_screen_scale"] = on
        self._save_cfg()
        self._live_curves = {}
        if not self.live_cb.isChecked() and self.last_dir:
            self._draw(self.last_dir)

    # ---- drawing
    def _plot_traces(self, traces, chs, timebase, reuse, trig=None):
        """traces {chN: (t, v)} real units; chs {chN: {scale, offset, units, probe}}. reuse: update existing curves."""
        pi = self.plot.getPlotItem()
        screen = self.scope_scale.isChecked()
        names = {}
        for k in traces:
            c = chs.get(k, {})
            unit = S.UNIT_SYMBOL.get(str(c.get("units", "")).upper(), c.get("units", ""))
            label = f"{k.upper()} {self._ch_names.get(k, '')}".strip()
            names[k] = (f"{label}  {S.fmt_si(c['scale'], unit + '/div')}" if screen and c.get("scale")
                        else f"{label} [{unit}]")
        if not reuse or self._lvl_line is None or set(names) != set(self._live_curves) or \
                any(self._live_curves[k][1] != names[k] for k in names):
            pi.clear()
            if pi.legend is not None:
                pi.legend.clear()
            self._live_curves = {k: (pi.plot(pen=pg.mkPen(CH_COLORS.get(k, "#ffffff"), width=1), name=names[k]), names[k])
                                 for k in traces}
            ax = pi.getAxis("left")
            if screen:
                pi.setLabel("left", "divisions")
                pi.enableAutoRange(y=False)
                pi.setYRange(-VDIV, VDIV, padding=0)
                ax.setTickSpacing(major=1, minor=0.2)
            else:
                pi.setLabel("left", "")
                ax.setTickSpacing()
                pi.enableAutoRange(y=True)
            dash = pg.mkPen("#E69F00", width=1, style=Qt.PenStyle.DashLine)
            self._t0_line = pg.InfiniteLine(0, angle=90, pen=dash)
            self._lvl_line = pg.InfiniteLine(0, angle=0, pen=dash)
            pi.addItem(self._t0_line, ignoreBounds=True)
            pi.addItem(self._lvl_line, ignoreBounds=True)
            bx = pi.getAxis("bottom")
            if screen and timebase:
                bx.setTickSpacing(major=timebase, minor=timebase / 5)
            else:
                bx.setTickSpacing()
        for k, (t, v) in traces.items():
            c = chs.get(k, {})
            y = (v + c.get("offset", 0.0)) / c["scale"] if screen and c.get("scale") else v
            self._live_curves[k][0].setData(t, y)
        if screen and traces:
            t0 = min(float(t[0]) for t, _ in traces.values())
            t1 = max(float(t[-1]) for t, _ in traces.values())
            pi.setXRange(t0, t1, padding=0)
        # trigger level marker (in the source channel's divisions, or real units)
        src = (trig or {}).get("source", "")
        c = chs.get("ch" + src[4:]) if src.startswith("CHAN") else None
        if c and "level" in trig:
            y = (trig["level"] + c.get("offset", 0.0)) / c["scale"] if screen and c.get("scale") else trig["level"]
            self._lvl_line.setPos(y)
            self._lvl_line.setPen(pg.mkPen(CH_COLORS.get("ch" + src[4:], "#E69F00"), width=1,
                                           style=Qt.PenStyle.DashLine))
            self._lvl_line.show()
        else:
            self._lvl_line.hide()
        self._shown = traces
        self._shown_units = {k: S.UNIT_SYMBOL.get(str(chs.get(k, {}).get("units", "")).upper(), "") for k in traces}

    def _on_live(self, data):
        if not self.live_cb.isChecked():
            return
        d = data["disp"]
        self._plot_traces(data["traces"], d, d["timebase"], reuse=True, trig=d.get("trigger"))
        self._show_status(d["trigger"].get("status", ""), d["trigger"].get("mode", "EDGE"))
        now = time.time()
        if self._live_t_draw:
            self.state_lbl.setText(f"live  {1 / max(now - self._live_t_draw, 1e-3):.1f} updates/s")
            self.state_lbl.setStyleSheet("")
        self._live_t_draw = now

    def _draw(self, d):
        try:
            c = S.load_capture(d)
        except (OSError, ValueError, KeyError):
            return
        st = c["meta"].get("settings", {})
        chs = st.get("channels", {})
        traces = {k: (c["t"], c[k]) for k in ("ch1", "ch2", "ch3", "ch4") if k in c}
        now_names = self._ch_names
        self._ch_names = c["meta"].get("channel_names") or now_names    # the names it was saved with
        try:
            self._plot_traces(traces, chs, st.get("timebase_s_div"), reuse=False, trig=st.get("trigger"))
        finally:
            self._live_curves = {}
            self._ch_names = now_names

    def _mouse_moved(self, pos):
        if not self._shown:
            return
        vb = self.plot.getPlotItem().vb
        if not self.plot.sceneBoundingRect().contains(pos):
            return
        x = vb.mapSceneToView(pos).x()
        parts = [f"t = {S.fmt_si(x, 's')}"]
        for k, (t, v) in self._shown.items():
            i = int(np.clip(np.searchsorted(t, x), 0, len(t) - 1))
            parts.append(f"<span style='color:{CH_COLORS.get(k, '#fff')}'>{self._ch_names.get(k) or k.upper()} "
                         f"{S.fmt_si(float(v[i]), self._shown_units.get(k, ''))}</span>")
        self.readout.setText("   ".join(parts))

    def _open_folder(self):
        d = self.last_dir or self._folder()
        if hasattr(os, "startfile") and os.path.isdir(d):
            os.startfile(d)                      # noqa: S606 - opens the user's own capture folder

    def _update_buttons(self):
        for b in (self.b_now, self.b_single, self.live_cb, *self.tb_buttons):
            b.setEnabled(self.connected)
        for b in self.trig_widgets:
            b.setEnabled(self.connected)
        for u in self.ch_ui.values():
            for b in (u["on"], *u["buttons"]):
                b.setEnabled(self.connected)
        if not self.connected and self.live_cb.isChecked():
            self.live_cb.setChecked(False)
        self.b_conn.setText("Disconnect" if self.connected else "Connect")
