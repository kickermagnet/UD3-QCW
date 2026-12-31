"""
rigol_scope.py - Rigol DS4000 and DS1000Z oscilloscope capture over LAN (Qt-free, standard library + numpy).

From RectMon (rectmon/scope.py), extended for the DS1000Z series (DS1074Z, DS1054Z, ...). What differs on those
is in MODELS and in the "window" branches of read_channel().

Talks SCPI over a plain TCP socket to the scope's raw SCPI port (5555 on Rigol LXI scopes), so no
VISA driver is needed. Set the scope's IP under Utility > IO Setting > LAN (or let DHCP give one and
read it there).

    s = RigolScope("192.168.1.50"); s.connect()
    print(s.idn())
    cap = capture(s, folder, "step_20A", mode="single", points="memory")  # arm, wait, read, save
    data = load_capture(cap["dir"])                                        # numpy arrays + metadata

A capture folder holds:
    meta.json     scope id, time/channel/trigger settings, per-channel preamble, PC times, label
    capture.npz   t [s] and ch1..ch4 [V or A, as the channel unit says] (float32)
    capture.csv   same data as text (only up to CSV_MAX_POINTS points)
    screen.bmp    screenshot (the GUI converts it to screen.png)

Waveform data: BYTE format, value = (raw - yreference - yorigin) * yincrement; t = xorigin + i * xincrement.
"Screen" reads the displayed record (:WAV:MODE NORM, ~1400 points). "memory" reads the whole acquisition
memory (:WAV:MODE RAW, scope stopped; set the scope's memory depth, e.g. 70 k, to choose the size;
refused above MAX_MEMORY_POINTS). A number reads that many points from the start. Batches: DS4000 style
(:WAV:RESet/:WAV:BEGin, :WAV:STATus? READ/IDLE, :WAV:END), falling back to :WAV:STARt/:WAV:STOP windows
used by later Rigol models.
"""
import json
import os
import re
import socket
import time

import numpy as np

DEFAULT_PORT = 5555
CSV_MAX_POINTS = 200_000
RAW_WINDOW = 250_000          # points per :WAV:STAR/:WAV:STOP window (fallback method)
MAX_MEMORY_POINTS = 7_000_000  # per channel; 56 Mpts would take minutes and ~0.5 GB as float


class ScopeError(Exception):
    pass


# model name pattern -> what differs between the families
MODELS = [
    (re.compile(r"(DS|MSO)4\d{3}"), {"family": "DS4000", "hdivs": 14, "screen_points": 1400, "raw_method": None}),
    # no :WAV:RES/:BEG/:STAT?/:POIN here, and a query it doesn't know gets no answer at all (= timeout)
    (re.compile(r"(DS|MSO)1\d{3}Z"), {"family": "DS1000Z", "hdivs": 12, "screen_points": 1200, "raw_method": "window"}),
]


def model_name(idn):
    """"DS4014" from "RIGOL TECHNOLOGIES,DS4014,DS4A...,00.02.03"."""
    parts = idn.split(",")
    return parts[1].strip().upper() if len(parts) > 1 else idn.strip()


class RigolScope:
    def __init__(self, host, port=DEFAULT_PORT, timeout=5.0, trace=None):
        self.host, self.port, self.timeout = host, int(port), float(timeout)
        self.trace = trace        # optional print-like function: every command and a summary of each reply
        self.sock = None
        self._buf = b""
        self.raw_method = None    # "batch" or "window", from the model or learned on the first RAW read
        self.model = None         # entry of MODELS, set by identify()

    # ------------------------------------------------------------ transport
    def connect(self):
        self.close()
        try:
            self.sock = socket.create_connection((self.host, self.port), timeout=self.timeout)
        except OSError as e:
            raise ScopeError(f"can't connect to {self.host}:{self.port} ({e})") from None
        self.sock.settimeout(self.timeout)
        self._buf = b""

    def close(self):
        if self.sock:
            try:
                self.sock.close()
            except OSError:
                pass
        self.sock = None

    @property
    def connected(self):
        return self.sock is not None

    def write(self, cmd):
        if not self.sock:
            raise ScopeError("not connected")
        if self.trace:
            self.trace(f"  > {cmd}")
        try:
            self.sock.sendall(cmd.encode("ascii") + b"\n")
        except OSError as e:
            self.close()
            raise ScopeError(f"send failed ({e})") from None

    def _recv(self, n_min, close_on_timeout=True):
        while len(self._buf) < n_min:
            try:
                chunk = self.sock.recv(1 << 20)
            except socket.timeout:
                if close_on_timeout:      # a late reply would be read as the answer to the next query
                    self.close()
                raise ScopeError("timeout waiting for the scope") from None
            except OSError as e:
                self.close()
                raise ScopeError(f"receive failed ({e})") from None
            if not chunk:
                self.close()
                raise ScopeError("scope closed the connection")
            self._buf += chunk

    def _readline(self):
        while b"\n" not in self._buf:
            self._recv(len(self._buf) + 1)
        line, self._buf = self._buf.split(b"\n", 1)
        line = line.decode("ascii", "replace").strip()
        if self.trace:
            self.trace(f"  < {line[:100]}")
        return line

    def query(self, cmd):
        self.write(cmd)
        return self._readline()

    def query_block(self, cmd, timeout=None):
        """IEEE 488.2 definite-length block: #<n><len digits><data>\\n."""
        old = self.timeout
        if timeout and self.sock:
            self.sock.settimeout(timeout)
        try:
            self.write(cmd)
            self._recv(2)
            if self._buf[:1] != b"#":
                line = self._readline()
                raise ScopeError(f"expected a data block from {cmd}, got '{line[:60]}'")
            nd = int(self._buf[1:2])
            self._recv(2 + nd)
            ln = int(self._buf[2:2 + nd])
            self._recv(2 + nd + ln)
            data = self._buf[2 + nd:2 + nd + ln]
            self._buf = self._buf[2 + nd + ln:]
            if self.trace:
                self.trace(f"  < block {ln} bytes")
            # trailing newline (may arrive a moment later)
            try:
                if not self._buf:
                    self.sock.settimeout(0.2)
                    self._recv(1, close_on_timeout=False)
            except ScopeError:
                pass
            if self._buf[:1] == b"\n":
                self._buf = self._buf[1:]
            return data
        finally:
            if self.sock:
                self.sock.settimeout(old)

    def qfloat(self, cmd):
        r = self.query(cmd)
        try:
            return float(r)
        except ValueError:
            raise ScopeError(f"{cmd} returned '{r}'") from None

    # ------------------------------------------------------------ instrument
    def idn(self):
        return self.query("*IDN?")

    def identify(self):
        """Works out which family this is (once). Refuses models with a different command set."""
        if self.model is None:
            idn = self.idn()
            name = model_name(idn)
            for pattern, info in MODELS:
                if pattern.match(name):
                    self.model = info
                    self.raw_method = info["raw_method"]
                    break
            else:
                raise ScopeError(f"'{name}' isn't supported, only the DS4000 and DS1000Z series are")
        return self.model

    def memory_depth(self):
        """Points in the last acquisition. The DS1000Z may answer AUTO: then it's sample rate x screen time."""
        reply = self.query(":ACQ:MDEP?")
        try:
            return int(float(reply))
        except ValueError:
            return round(self.qfloat(":ACQ:SRAT?") * self.qfloat(":TIM:SCAL?") * self.identify()["hdivs"])

    def error(self):
        return self.query(":SYST:ERR?")

    def run(self):
        self.write(":RUN")

    def stop(self):
        self.write(":STOP")

    def single(self):
        self.write(":SING")

    def force_trigger(self):
        self.write(":TFOR")

    def trigger_status(self):
        """TD, WAIT, RUN, AUTO or STOP."""
        return self.query(":TRIG:STAT?").upper()

    def channels_on(self):
        return [ch for ch in (1, 2, 3, 4) if self.query(f":CHAN{ch}:DISP?").strip() in ("1", "ON")]

    def display_settings(self):
        """What's needed to draw the traces like the screen: {"timebase": s/div, "tb_offset": s,
        "ch1": {"on", "scale", "offset", "probe", "units"}, ...} for all four channels."""
        out = {"timebase": self.qfloat(":TIM:SCAL?"), "tb_offset": self.qfloat(":TIM:OFFS?"),
               "trigger": self.trigger_settings()}
        for ch in (1, 2, 3, 4):
            out[f"ch{ch}"] = {"on": self.query(f":CHAN{ch}:DISP?").strip() in ("1", "ON"),
                              "scale": self.qfloat(f":CHAN{ch}:SCAL?"), "offset": self.qfloat(f":CHAN{ch}:OFFS?"),
                              "probe": self.qfloat(f":CHAN{ch}:PROB?"), "units": self.query(f":CHAN{ch}:UNIT?")}
        return out

    def trigger_settings(self):
        """Edge trigger: source (CHAN1..4, EXT, EXT5, ACL), slope (POS, NEG, RFAL), level, sweep (AUTO, NORM,
        SING), coupling (DC, AC, LFR, HFR), mode (EDGE, PULS, ...), status (TD, WAIT, RUN, AUTO, STOP)."""
        t = {"mode": self.query(":TRIG:MODE?").upper(), "sweep": self.query(":TRIG:SWE?").upper(),
             "coupling": self.query(":TRIG:COUP?").upper(), "status": self.trigger_status()}
        t["source"] = self.query(":TRIG:EDG:SOUR?").upper()
        t["slope"] = self.query(":TRIG:EDG:SLOP?").upper()
        t["level"] = self.qfloat(":TRIG:EDG:LEV?")
        return t

    def set_trigger(self, source=None, slope=None, level=None, sweep=None, coupling=None):
        """Sets edge triggering (switches the trigger mode to EDGE when source/slope/level is given)."""
        if source is not None or slope is not None or level is not None:
            self.write(":TRIG:MODE EDGE")
        if source is not None:
            self.write(f":TRIG:EDG:SOUR {source}")
        if slope is not None:
            self.write(f":TRIG:EDG:SLOP {slope}")
        if level is not None:
            self.write(f":TRIG:EDG:LEV {level:.6g}")
        if coupling is not None:
            self.write(f":TRIG:COUP {coupling}")
        if sweep is not None:
            self.write(f":TRIG:SWE {sweep}")

    def set_channel(self, ch, scale=None, offset=None, on=None):
        """Scale per division and offset in the channel's units (probe ratio included, as on the screen).
        The scope rounds or limits what it can't do; read display_settings() back to see what it took."""
        if on is not None:
            self.write(f":CHAN{ch}:DISP {'ON' if on else 'OFF'}")
        if scale is not None:
            self.write(f":CHAN{ch}:SCAL {scale:.6g}")
        if offset is not None:
            self.write(f":CHAN{ch}:OFFS {offset:.6g}")

    def set_timebase(self, scale=None, offset=None):
        if scale is not None:
            self.write(f":TIM:SCAL {scale:.6g}")
        if offset is not None:
            self.write(f":TIM:OFFS {offset:.6g}")

    def read_screen(self, channels):
        """Live view: the displayed trace of each channel (doesn't stop the scope). Returns {chN: (t, v)}."""
        out = {}
        for ch in channels:
            t, v, _ = self.read_channel(ch, None)
            out[f"ch{ch}"] = (t, v)
        return out

    def settings(self, channels):
        s = {"timebase_s_div": self.qfloat(":TIM:SCAL?"), "timebase_offset_s": self.qfloat(":TIM:OFFS?"),
             "sample_rate": self.qfloat(":ACQ:SRAT?"), "memory_depth": self.query(":ACQ:MDEP?"),
             "trigger": {"mode": self.query(":TRIG:MODE?"), "sweep": self.query(":TRIG:SWE?")}}
        try:
            s["trigger"]["source"] = self.query(":TRIG:EDG:SOUR?")
            s["trigger"]["level"] = self.qfloat(":TRIG:EDG:LEV?")
            s["trigger"]["slope"] = self.query(":TRIG:EDG:SLOP?")
        except ScopeError:
            pass
        s["channels"] = {}
        for ch in channels:
            c = {}
            for key, cmd in (("scale", "SCAL"), ("offset", "OFFS"), ("probe", "PROB")):
                c[key] = self.qfloat(f":CHAN{ch}:{cmd}?")
            for key, cmd in (("coupling", "COUP"), ("units", "UNIT"), ("bw_limit", "BWL")):
                c[key] = self.query(f":CHAN{ch}:{cmd}?")
            s["channels"][f"ch{ch}"] = c
        return s

    def preamble(self):
        p = self.query(":WAV:PRE?").split(",")
        if len(p) < 10:
            raise ScopeError(f"bad preamble '{','.join(p)}'")
        keys = ["format", "type", "points", "count", "xincrement", "xorigin", "xreference",
                "yincrement", "yorigin", "yreference"]
        out = {}
        for k, v in zip(keys, p):
            out[k] = float(v)
        for k in ("format", "type", "points", "count"):
            out[k] = int(out[k])
        return out

    def read_channel(self, ch, points=None, progress=None):
        """points None/0: the displayed record (NORM). "memory": all of the acquisition memory. A number: that many
        memory points from the start. Memory reads need the scope stopped. Returns (t, values, preamble)."""
        window = self.identify()["family"] == "DS1000Z"
        self.write(f":WAV:SOUR CHAN{ch}")
        self.write(":WAV:FORM BYTE")
        if not points:
            self.write(":WAV:MODE NORM")
            if window:          # a memory read leaves its window behind
                self.write(":WAV:STAR 1")
                self.write(f":WAV:STOP {self.model['screen_points']}")
            pre = self.preamble()
            raw = self.query_block(":WAV:DATA?")
        else:
            self.write(":WAV:MODE RAW")
            pre = self.preamble()
            depth = self.memory_depth() if window else pre["points"]
            if depth <= 0:
                raise ScopeError(f"the scope reports {depth} points in memory")
            n = depth if points == "memory" else min(int(points), depth)
            if n > MAX_MEMORY_POINTS:
                raise ScopeError(f"memory depth is {depth / 1e6:g} Mpts; set it to {MAX_MEMORY_POINTS / 1e6:g} M or "
                                 f"less on the scope (Acquire > Mem Depth), or capture the screen")
            if not window:
                self.write(f":WAV:POIN {n}")
            raw = self._read_raw(n, progress)
            if len(raw) == 0:
                raise ScopeError(f"memory read of CH{ch} returned no data (errors: {self.drain_errors() or 'none'})")
        a = np.frombuffer(raw, dtype=np.uint8).astype(np.float32)
        v = (a - pre["yreference"] - pre["yorigin"]) * pre["yincrement"]
        t = pre["xorigin"] + np.arange(len(v), dtype=np.float64) * pre["xincrement"]
        return t, v.astype(np.float32), pre

    def drain_errors(self, limit=10):
        out = []
        for _ in range(limit):
            e = self.error()
            if e.startswith("0,") or e.startswith("+0,") or not e:
                break
            out.append(e)
        return out

    def _read_raw(self, n, progress=None):
        if self.raw_method == "window":
            return self._read_raw_windows(n, progress)
        # DS4000 batch protocol
        try:
            self.write(":WAV:RES")
            self.write(":WAV:BEG")
            out = bytearray()
            for _ in range(10000):
                st = self.query(":WAV:STAT?")
                m = re.match(r"\s*(READ|IDLE)\b", st, re.I)
                if not m:
                    raise ScopeError(f"unexpected :WAV:STAT? reply '{st}'")
                out += self.query_block(":WAV:DATA?", timeout=max(self.timeout, 20))
                if progress:
                    progress(len(out), n)
                if m.group(1).upper() == "IDLE":
                    break
            self.write(":WAV:END")
            if len(out) >= min(n, 1):
                self.raw_method = "batch"
                return bytes(out[:n])
            raise ScopeError("no data from batch read")
        except ScopeError as first:
            if self.raw_method == "batch" or not self.sock:
                raise
            try:
                self.drain_errors()
            except ScopeError:
                raise first
            self.raw_method = "window"
            return self._read_raw_windows(n, progress)

    def _read_raw_windows(self, n, progress=None):
        """later Rigol models: explicit :WAV:STARt/:WAV:STOP windows."""
        out = bytearray()
        i = 1
        while i <= n:
            j = min(n, i + RAW_WINDOW - 1)
            self.write(f":WAV:STAR {i}")
            self.write(f":WAV:STOP {j}")
            out += self.query_block(":WAV:DATA?", timeout=max(self.timeout, 20))
            if progress:
                progress(len(out), n)
            i = j + 1
        return bytes(out)

    def screenshot(self):
        """Screen image as BMP bytes."""
        return self.query_block(":DISP:DATA?", timeout=max(self.timeout, 20))


# ------------------------------------------------------------------ capture
UNIT_SYMBOL = {"VOLT": "V", "AMP": "A", "WATT": "W", "UNKN": "U"}
VERTICAL_DIVS = 8          # both families; the horizontal divisions are in MODELS


def step_125(value, up, ratio=1.0):
    """Next value in the scope's 1-2-5 knob sequence (value/ratio is the 1-2-5 part, e.g. ratio = probe)."""
    import math
    x = value / ratio
    e = math.floor(math.log10(x) + 1e-9)
    seq = [1, 2, 5, 10, 20, 50]
    m = [k * 10 ** e for k in seq]
    if up:
        nxt = next((v for v in m if v > x * 1.001), m[-1])
    else:
        nxt = next((v for v in reversed([k * 10 ** (e - 1) for k in seq] + m) if v < x * 0.999), x)
    return float(f"{nxt * ratio:.6g}")


def fmt_si(v, unit):
    """500 mA, 2 ms, 25 V ..."""
    a = abs(v)
    for f, p in ((1e9, "G"), (1e6, "M"), (1e3, "k"), (1, ""), (1e-3, "m"), (1e-6, "µ"), (1e-9, "n")):
        if a >= f * 0.9995 or f == 1e-9:
            return f"{v / f:.4g} {p}{unit}"
    return f"{v:g} {unit}"


def arm_for_shot(scope):
    """:SING, then wait until the scope is really ready: armed, and with enough time recorded before the
    trigger point. Used when we cause the trigger ourselves, so that the start isn't missed."""
    before = scope.identify()["hdivs"] / 2 * scope.qfloat(":TIM:SCAL?") - scope.qfloat(":TIM:OFFS?")
    scope.single()
    t_end = time.time() + 2
    while scope.trigger_status().startswith("STOP"):
        if time.time() > t_end:
            raise ScopeError("the scope didn't arm, or triggered at once: check the trigger level")
        time.sleep(0.02)
    time.sleep(min(max(before, 0), 5) + 0.05)
    if scope.trigger_status().startswith("STOP"):
        raise ScopeError("the scope triggered before the shot: check the trigger level")


def wait_triggered(scope, timeout_s, poll_s=0.05, should_stop=None, meta=None, armed_seen=False):
    """After :SING: wait until the acquisition has finished (status STOP). Returns the PC time it was seen.
    A scope that was stopped can still say STOP for a moment after :SING, so first wait (up to 0.5 s) to see
    it leave STOP; if it never does, it most likely triggered at once."""
    t_arm = time.time()
    seen_armed = armed_seen
    while not seen_armed and time.time() - t_arm < 0.5:
        if not scope.trigger_status().startswith("STOP"):
            seen_armed = True
            break
        time.sleep(0.02)
    if meta is not None:
        meta["armed_state_seen"] = seen_armed
    if not seen_armed:
        return time.time()
    t_end = time.time() + timeout_s
    while time.time() < t_end:
        if should_stop and should_stop():
            raise ScopeError("cancelled")
        st = scope.trigger_status()
        if st.startswith("STOP"):
            return time.time()
        time.sleep(poll_s)
    raise ScopeError(f"no trigger within {timeout_s:g} s")


def safe_label(label):
    s = re.sub(r"[^A-Za-z0-9_.-]+", "_", (label or "").strip()).strip("_")
    return s[:60] or "capture"


def capture(scope, folder, label="", mode="now", points=None, screenshot=True, timeout_s=30.0,
            armed=False, extra_meta=None, progress=None, should_stop=None, data=True, on_armed=None):
    """mode 'now': stop and read the last acquisition (restarts the scope if it was running).
    mode 'single': arm (unless armed=True: :SING already sent), wait for the trigger, read.
    on_armed: called once a single capture is ready for its trigger, e.g. to fire the shot.
    data=False: screenshot only (plus meta.json) - no waveform read, and 'now' doesn't stop the scope.
    Returns a summary dict (dir, channels, points, times)."""
    if not data:
        return _capture_png(scope, folder, label, mode, timeout_s, armed, extra_meta, should_stop, on_armed)
    meta = {"label": label, "mode": mode, "points_requested": points or "screen", "pc_time_start": time.time()}
    if points in ("mem", "max", -2):
        points = "memory"
    status0 = scope.trigger_status()
    was_running = not status0.startswith("STOP")
    if mode == "single":
        if on_armed:
            arm_for_shot(scope)
            meta["pc_time_armed"] = time.time()
            on_armed()
        elif not armed:
            scope.single()
            meta["pc_time_armed"] = time.time()
        meta["pc_time_triggered"] = wait_triggered(scope, timeout_s, should_stop=should_stop, meta=meta,
                                                   armed_seen=bool(on_armed))
    else:
        # stop so all channels come from the same acquisition; restarted afterwards if it was running
        scope.stop()
        time.sleep(0.05)
        meta["pc_time_triggered"] = time.time()
    try:
        chans = scope.channels_on()
        if not chans:
            raise ScopeError("no channels are switched on")
        meta["idn"] = scope.idn()
        meta["settings"] = scope.settings(chans)
        data, pres = {}, {}
        t = None
        for k, ch in enumerate(chans):
            cb = (lambda got, n, k=k: progress(k, len(chans), got, n)) if progress else None
            tt, v, pre = scope.read_channel(ch, points, cb)
            data[f"ch{ch}"] = v
            pres[f"ch{ch}"] = pre
            if t is None or len(tt) < len(t):
                t = tt
        n = min(len(v) for v in data.values())
        t = t[:n]
        for key in data:
            data[key] = data[key][:n]
        shot = scope.screenshot() if screenshot else None
    finally:
        if mode == "now" and was_running:
            scope.run()
    meta["preamble"] = pres
    meta["points"] = int(n)
    meta["pc_time_done"] = time.time()
    if extra_meta:
        meta.update(extra_meta)

    stamp = time.strftime("%H%M%S", time.localtime(meta["pc_time_triggered"]))
    d = os.path.join(folder, f"{stamp}_{safe_label(label)}")
    k = 2
    while os.path.exists(d):
        d = os.path.join(folder, f"{stamp}_{safe_label(label)}_{k}")
        k += 1
    os.makedirs(d)
    np.savez_compressed(os.path.join(d, "capture.npz"), t=t, **data)
    if n <= CSV_MAX_POINTS:
        units = {key: meta["settings"]["channels"][key]["units"] for key in data}
        names = meta.get("channel_names") or {}
        cols = list(data)
        with open(os.path.join(d, "capture.csv"), "w", encoding="utf-8") as f:
            f.write("t_s," + ",".join(f"{c}_{units[c]}" + (f" ({names[c].replace(',', ' ')})" if names.get(c) else "") for c in cols) + "\n")
            arr = np.column_stack([t] + [data[c] for c in cols])
            np.savetxt(f, arr, delimiter=",", fmt="%.6g")
    if shot:
        with open(os.path.join(d, "screen.bmp"), "wb") as f:
            f.write(shot)
    with open(os.path.join(d, "meta.json"), "w", encoding="utf-8") as f:
        json.dump(meta, f, indent=2)
    return {"dir": d, "channels": list(data), "points": int(n), "label": label,
            "t_trig": meta["pc_time_triggered"], "screenshot": bool(shot)}


def _capture_png(scope, folder, label, mode, timeout_s, armed, extra_meta, should_stop, on_armed=None):
    """Screenshot-only capture: HHMMSS_label.bmp + .json straight in folder (the GUI converts the bmp to .png)."""
    meta = {"label": label, "mode": mode, "points_requested": "png only", "pc_time_start": time.time()}
    if mode == "single":
        if on_armed:
            arm_for_shot(scope)
            meta["pc_time_armed"] = time.time()
            on_armed()
        elif not armed:
            scope.single()
            meta["pc_time_armed"] = time.time()
        meta["pc_time_triggered"] = wait_triggered(scope, timeout_s, should_stop=should_stop, meta=meta,
                                                   armed_seen=bool(on_armed))
    else:
        meta["pc_time_triggered"] = time.time()      # the scope keeps running
    chans = scope.channels_on()
    meta["idn"] = scope.idn()
    meta["settings"] = scope.settings(chans)
    shot = scope.screenshot()
    meta["points"] = 0
    meta["pc_time_done"] = time.time()
    if extra_meta:
        meta.update(extra_meta)
    # flat files in the folder (no sub-folder per shot): HHMMSS_label.bmp (-> .png in the GUI) + .json
    stamp = time.strftime("%H%M%S", time.localtime(meta["pc_time_triggered"]))
    os.makedirs(folder, exist_ok=True)
    base = os.path.join(folder, f"{stamp}_{safe_label(label)}")
    k = 2
    while os.path.exists(base + ".png") or os.path.exists(base + ".bmp"):
        base = os.path.join(folder, f"{stamp}_{safe_label(label)}_{k}")
        k += 1
    with open(base + ".bmp", "wb") as f:
        f.write(shot)
    with open(base + ".json", "w", encoding="utf-8") as f:
        json.dump(meta, f, indent=2)
    return {"dir": folder, "bmp": base + ".bmp", "channels": [f"ch{c}" for c in chans], "points": 0,
            "label": label, "t_trig": meta["pc_time_triggered"], "screenshot": True, "png_only": True}


def load_capture(path):
    """Read a capture folder back: {'t': array, 'ch1': array, ..., 'meta': dict}."""
    out = {}
    with np.load(os.path.join(path, "capture.npz")) as z:
        for k in z.files:
            out[k] = z[k]
    with open(os.path.join(path, "meta.json"), encoding="utf-8") as f:
        out["meta"] = json.load(f)
    return out


def _selftest(host, port=DEFAULT_PORT, folder=None):
    """python rigol_scope.py IP  - check the connection and each capture method, save two test captures
    (in scope_selftest next to the program)."""
    if folder is None:
        folder = os.path.join(os.path.dirname(os.path.abspath(__file__)), "scope_selftest")
    print(f"connecting to {host}:{port} …")
    s = RigolScope(host, port)
    s.connect()
    print("  id:        ", s.idn(), f"({s.identify()['family']} commands)")
    print("  errors:    ", s.drain_errors() or "none")
    ch = s.channels_on()
    print("  channels on:", ch)
    st = s.settings(ch)
    print(f"  timebase {st['timebase_s_div']:g} s/div, {st['sample_rate']:g} Sa/s, memory depth {st['memory_depth']}")
    for c, v in st["channels"].items():
        print(f"  {c}: {v['scale']:g} {v['units']}/div, probe {v['probe']:g}x, {v['coupling']}")
    t0 = time.time()
    r = capture(s, folder, "screen_test")
    print(f"  screen capture: {r['points']} pts in {time.time() - t0:.1f} s -> {r['dir']}")
    t0 = time.time()
    print("  memory capture (whole memory; every command and reply shown):")
    s.trace = print
    try:
        r = capture(s, folder, "memory_test", points="memory", screenshot=False)
    finally:
        s.trace = None
    print(f"  memory capture: {r['points']} pts in {time.time() - t0:.1f} s ({s.raw_method} read) -> {r['dir']}")
    print("  errors:    ", s.drain_errors() or "none")
    s.close()
    print("OK")


if __name__ == "__main__":
    import sys
    if len(sys.argv) < 2:
        print("usage: python rigol_scope.py SCOPE_IP [port]")
        sys.exit(1)
    _selftest(sys.argv[1], int(sys.argv[2]) if len(sys.argv) > 2 else DEFAULT_PORT)
