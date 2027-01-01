"""Works out what the coil and the spark did during a pulse, from a scope capture of the whole ramp.

Needs bridge (drive) voltage and primary current. Secondary current is optional, it is only used as a check.
The steps:
 1. For every short piece of the pulse: frequency, and the amplitude and phase of both signals at that frequency.
 2. The coil's equations are solved backwards. Voltage and current at the primary give the secondary current and
    the top voltage, and what the coil itself doesn't explain is the spark: a capacitance in series with a resistance.
 3. Spark capacitance gives an estimate of the length.
Nothing here measures the top voltage or the spark directly, so the result is as good as the coil's values.

"python ramp_analysis.py FOLDER" prints the summary of a capture without the GUI."""
import csv
import json
import re
import sys
from datetime import datetime
from pathlib import Path

import numpy as np

COILS_PATH = Path(__file__).with_name("coils.json")
INCH = 0.0254
ENOUGH_RATE = 20e6          # samples per second. Anything above this is averaged down, to save time and memory

# name, unit, what one unit is in SI, text. All of them can be edited in the GUI
FIELDS = (
    ("lp", "uH", 1e-6, "Primary inductance, secondary open"),
    ("lx", "uH", 1e-6, "Extra inductance in series with the primary: leads, wiring"),
    ("ls", "mH", 1e-3, "Secondary inductance, primary open"),
    ("leak", "uH", 1e-6, "Leakage: primary inductance with the secondary shorted, without leads. 0 = use k instead"),
    ("k", "", 1, "Coupling. Only used when the leakage is 0"),
    ("cp", "nF", 1e-9, "Primary tank capacitor. 0 = none, the bridge drives the primary directly"),
    ("rp", "ohm", 1, "Primary resistance, including the bridge"),
    ("rs", "ohm", 1, "Secondary resistance"),
    ("cs", "pF", 1e-12, "Secondary capacitance with topload, no spark"),
    ("c0", "pF", 1e-12, "Spark capacitance at zero length"),
    ("cpm", "pF/m", 1e-12, "Spark capacitance per metre, turns capacitance into length"),
    ("delay", "nS", 1e-9, "How much later the current reading is than the voltage reading. Probes, CT and scope together"),
    ("np", "turns", 1, "Primary turns, for the core flux. 0 = air core"),
    ("ae", "mm2", 1e-6, "Core area"),
    ("share", "", 1, "Part of the leakage that counts as primary leakage where the flux is highest"),
)

DEFAULT_COILS = {
    "Ferrite 10:341": dict(lp=231, lx=0.65, ls=271.3, leak=4.15, k=0, cp=0, rp=0.15, rs=20, cs=17.8, c0=1, cpm=9.8,
                           delay=18, np=10, ae=198, share=0.7),
    "TeslaGun V1": dict(lp=16.69, lx=2.35, ls=7.869, leak=0, k=0.3386, cp=14.75, rp=0.41, rs=127, cs=28.4, c0=1,
                        cpm=17, delay=-62, np=0, ae=0, share=0),
}

# what the result could be off by if these are not quite right: (value, relative, absolute in SI)
DOUBTS = (("lx", 0, 0.05e-6), ("leak", 0.02, 0), ("k", 0.01, 0), ("cp", 0.01, 0), ("cs", 0.015, 0), ("delay", 0, 10e-9),
          ("amps", 0.03, 0), ("volts", 0.02, 0), ("rp", 0.2, 0))


class AnalysisError(Exception):
    pass


def load_coils():
    try:
        coils = json.loads(COILS_PATH.read_text(encoding="utf-8"))
        coils = {str(name): {**DEFAULT_COILS["Ferrite 10:341"], **{k: float(v) for k, v in c.items()}}
                 for name, c in coils.items()}
        if coils:
            return coils
    except (OSError, ValueError, AttributeError, TypeError):
        pass
    return {name: dict(c) for name, c in DEFAULT_COILS.items()}


def save_coils(coils):
    COILS_PATH.write_text(json.dumps(coils, indent=1), encoding="utf-8")


# reading the files ------------------------------------------------------


class Capture:
    """A folder that the Scope panel made, with the UD3's own recording of the same pulse if there is one."""

    def __init__(self, folder):
        self.folder = Path(folder)
        try:
            with np.load(self.folder / "capture.npz") as z:
                t = z["t"]
                if len(t) < 100 or not t[-1] > t[0]:
                    raise ValueError("it is empty")
                every = max(1, int((len(t) - 1) / (t[-1] - t[0]) / ENOUGH_RATE))
                n = len(t) // every
                self.t = np.array(t[:n * every].reshape(n, every).mean(axis=1), float)
                del t
                self.channels = {k: z[k][:n * every].reshape(n, every).mean(axis=1, dtype=float)
                                 for k in z.files if k != "t"}
                self.averaged = every
        except (OSError, KeyError, ValueError) as e:
            raise AnalysisError(f"Can't read the waveforms of this capture ({type(e).__name__})")
        try:
            self.meta = json.loads((self.folder / "meta.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            self.meta = {}
        self.label = self.meta.get("label") or self.folder.name
        self.names = self.meta.get("channel_names") or {}
        self._find_ud3()

    def guess_channels(self):
        """(voltage, primary current, secondary current or None)"""
        found = {}
        for ch in self.channels:
            name = (self.names.get(ch) or "").lower()
            if "sec" in name:
                found.setdefault("sec", ch)
            elif "volt" in name or "bridge" in name or "drive" in name:
                found.setdefault("volts", ch)
            elif "pri" in name or "current" in name:
                found.setdefault("amps", ch)
        used = set(found.values())
        for role, ch in (("volts", "ch2"), ("amps", "ch1"), ("sec", "ch3")):       # how the scope was always wired
            if role not in found and ch in self.channels and ch not in used and not self.names.get(ch):
                found[role] = ch
        return found.get("volts"), found.get("amps"), found.get("sec")

    def _lines(self, name):
        try:
            with open(self.folder.parents[1] / name, encoding="utf-8") as f:
                for line in f:
                    try:
                        yield json.loads(line)
                    except ValueError:
                        pass
        except (OSError, IndexError):
            return

    def _find_ud3(self):
        """The UD3 counts its pulses, and the count at the time of the capture is in meta.json."""
        self.pulse = self.shot = None
        ud3 = (self.meta.get("units_now") or {}).get("UD3") or {}
        number = ud3.get("pulses")
        taken = self.meta.get("pc_time_triggered")
        if self.meta.get("shot"):           # armed by the GUI, so the telemetry is from before the shot
            number = number + 1 if number is not None else None
        for p in self._lines("pulses.jsonl"):
            if number is not None and p.get("pulse") == number:
                self.pulse = p
        # the GUI sometimes saves the recording before it knows how long the UD3 waited for the spark
        if self.pulse and not self.pulse.get("start_len") and not self.meta.get("shot"):
            self.pulse = {**self.pulse, "start_len": ud3.get("start_len") or 0}
        when = self.pulse["time"] if self.pulse else datetime.fromtimestamp(taken).isoformat() if taken else None
        for s in self._lines("shots.jsonl"):
            if self.meta.get("shot"):
                if s.get("shot") == self.meta["shot"]:
                    self.shot = s
            elif when and s.get("time", "") <= when:
                self.shot = s
        self.ud3 = ud3

    def label_length(self):
        """Metres, from a label such as 81" strike"""
        m = re.search(r"(\d+(?:\.\d+)?)\s*(?:\"|''|in\b|inch)", self.label)
        return float(m.group(1)) * INCH if m else None


# signal processing ------------------------------------------------------


def _smooth(y, n):
    """Moving average that skips gaps"""
    y = np.asarray(y)
    good = np.isfinite(y)
    k = np.ones(n)
    total = np.convolve(np.where(good, y, 0), k, "same")
    count = np.convolve(good.astype(float), k, "same")
    return np.where(good, total / np.maximum(count, 1), np.nan)


def find_pulse(t, v, block=20e-6):
    """Start and end of the time that the bridge is switching"""
    dt = (t[-1] - t[0]) / (len(t) - 1)
    n = max(4, int(round(block / dt)))
    m = len(v) // n
    if m < 20:
        raise AnalysisError("This capture is too short, it has to show the whole ramp")
    level = np.abs(v[:m * n].reshape(m, n)).max(axis=1)
    top = np.percentile(level, 99)
    quiet = np.percentile(level, 2)
    on = level > max(0.25 * top, min(3 * quiet, 0.5 * top))
    if top <= 0 or not on.any():
        raise AnalysisError("No pulse found on the drive voltage channel")
    # the longest stretch, and gaps of less than 0.2 mS don't count
    idx = np.flatnonzero(on)
    cuts = np.flatnonzero(np.diff(idx) > 0.2e-3 / block)
    starts, ends = np.r_[idx[0], idx[cuts + 1]], np.r_[idx[cuts], idx[-1]]
    j = np.argmax(ends - starts)
    return t[starts[j] * n], t[min((ends[j] + 1) * n, len(t) - 1)], starts[j] == 0, ends[j] >= m - 1


def demodulate(t, v, i, s, t0, t1, window=200e-6, step=50e-6, progress=None):
    """Frequency and phasors (peak values) for every step. Phasors turn like exp(+j w t)."""
    dt = (t[-1] - t[0]) / (len(t) - 1)
    n = int(round(window / dt))
    if n < 200:
        raise AnalysisError("The sample rate is too low for this, use more scope memory")
    w = np.hanning(n + 2)[1:-1]
    tt = (np.arange(n) - (n - 1) / 2) * dt
    left, right = tt < 0, tt >= 0
    nfft = 2 ** int(np.ceil(np.log2(4 * n)))
    freqs = np.fft.rfftfreq(nfft, dt)
    band = (freqs > 60e3) & (freqs < min(1.5e6, 0.45 / dt))
    if not band.any():
        raise AnalysisError("The sample rate is too low for this, use more scope memory")
    first = np.flatnonzero(band)[0]
    starts = np.arange(int(round((t0 - t[0]) / dt)), int(round((t1 - t[0]) / dt)) - n + 1, max(1, int(round(step / dt))))
    starts = starts[(starts >= 0) & (starts + n <= len(t))]
    if len(starts) < 10:
        raise AnalysisError("The pulse is too short, it has to show the whole ramp")
    out = {k: np.full(len(starts), np.nan, complex) for k in ("V", "I", "S")}
    f_out, bus, duty = (np.full(len(starts), np.nan) for _ in range(3))
    last = None
    for j, a in enumerate(starts):
        x, y = i[a:a + n], v[a:a + n]
        x0 = x - np.average(x, weights=w)
        if last is None:
            spectrum = np.abs(np.fft.rfft(x0 * w, nfft))
            f = freqs[first + np.argmax(spectrum[band])]
        else:
            f = last
        ok = False
        for _ in range(8):          # the phase turns between the two halves as long as the frequency is off
            z = x0 * w * np.exp(-2j * np.pi * f * tt)
            l, r = z[left].sum(), z[right].sum()
            apart = (np.sum(w[right] * tt[right]) / w[right].sum()) * 2
            change = np.angle(r * np.conj(l)) / (2 * np.pi * apart)
            f += change
            if abs(change) < 1:
                ok = True
                break
        strength = abs(l + r) / (np.sqrt(np.sum(w * x0 ** 2) * w.sum() / 2) + 1e-30)      # 1 = a clean sine
        if not ok or strength < 0.5 or not 60e3 < f < 1.5e6:
            last = None             # lost it, look again over the whole band
            continue
        last = f
        f_out[j] = f
        turn = np.exp(-2j * np.pi * f * tt) * w * (2 / w.sum())
        out["I"][j] = np.sum(x0 * turn)
        out["V"][j] = np.sum((y - np.average(y, weights=w)) * turn)
        if s is not None:
            q = s[a:a + n]
            out["S"][j] = np.sum((q - np.average(q, weights=w)) * turn)
        # height and width of the bridge pulses
        mag = np.abs(y)
        half = np.percentile(mag, 99) / 2
        high = mag > half
        bus[j] = np.median(mag[high]) if high.any() else np.nan
        duty[j] = high.mean()
        if progress and j % 50 == 0:
            progress(j / len(starts))
    if np.isfinite(f_out).mean() < 0.5:
        raise AnalysisError("There is no clear oscillation on the primary current channel. Are the channels right?")
    return t[starts] + (n - 1) / 2 * dt, f_out, out["V"], out["I"], out["S"] if s is not None else None, bus, duty


# the coil ---------------------------------------------------------------


def coil_si(coil):
    c = {name: float(coil.get(name, 0)) * scale for name, _, scale, _ in FIELDS}
    if c["lp"] <= 0 or c["ls"] <= 0:
        raise AnalysisError("The coil needs a primary and a secondary inductance")
    if c["leak"] <= 0 and not 0 < c["k"] < 1:
        raise AnalysisError("The coil needs a leakage inductance, or a coupling between 0 and 1")
    if c["leak"] >= c["lp"]:
        raise AnalysisError("The leakage can't be more than the primary inductance")
    c["amps"] = c["volts"] = 1.0
    return c


def _coupling(c):
    return np.sqrt(1 - c["leak"] / c["lp"]) if c["leak"] > 0 else c["k"]


def invert(c, f, V, I, slope):
    """From the phasors at the primary to the spark. slope: how fast the amplitude grows, 1/S."""
    with np.errstate(all="ignore"):         # there can be gaps in the data
        return _invert(c, f, V, I, slope)


def _invert(c, f, V, I, slope):
    V = V * c["volts"]
    I = I * c["amps"] * np.exp(2j * np.pi * f * c["delay"])     # undo the delay of the current reading
    p = slope + 2j * np.pi * f
    w = 2 * np.pi * f
    k = _coupling(c)
    mutual = k * np.sqrt(c["lp"] * c["ls"])
    zp = c["rp"] + p * (c["lp"] + c["lx"]) + (1 / (p * c["cp"]) if c["cp"] > 0 else 0)
    i2 = (V - zp * I) / (p * mutual)                            # the sign is that of a current out of the top
    vt = -(p * mutual * I + (c["rs"] + p * c["ls"]) * i2)
    y = i2 / vt - p * c["cs"]                                   # what is left is the spark
    z = 1 / y
    cap = -1 / (w * z.imag)
    res = z.real
    p_in = 0.5 * (V * np.conj(I)).real
    p_spark = 0.5 * np.abs(vt) ** 2 * y.real
    out = {"vtop": np.abs(vt), "i2": np.abs(i2), "p_in": p_in, "p_spark": p_spark, "y": y,
           "p_pri": 0.5 * np.abs(I) ** 2 * c["rp"], "p_sec": 0.5 * np.abs(i2) ** 2 * c["rs"],
           "c_spark": cap, "r_spark": res, "x_spark": 1 / (w * cap), "phase": np.angle(V / I), "amps": np.abs(I),
           "i2_complex": i2, "i_complex": I}
    if c["np"] > 0 and c["ae"] > 0:
        leak = c["leak"] if c["leak"] > 0 else c["lp"] * (1 - k * k)
        cap_v = I / (p * c["cp"]) if c["cp"] > 0 else 0
        core = V - cap_v - I * (c["rp"] + p * (c["lx"] + c["share"] * leak))
        out["flux"] = np.abs(core) / (w * c["np"] * c["ae"])
    return out


def resonances(c, extra=0.0):
    """Frequencies where the loss-free coil has no phase between voltage and current"""
    f = np.linspace(80e3, 1.2e6, 40000)
    w = 2 * np.pi * f
    k = _coupling(c)
    x = w * (c["lp"] + c["lx"]) - (1 / (w * c["cp"]) if c["cp"] > 0 else 0)
    xs = w * c["ls"] - 1 / (w * (c["cs"] + extra))
    num = x * xs - w * w * k * k * c["lp"] * c["ls"]        # x - (wM)^2/xs = 0
    at = np.flatnonzero(np.diff(np.sign(num)) != 0)
    return f[at]


# all of it --------------------------------------------------------------


def phasors(capture, volts, amps, sec=None, progress=None):
    """The slow part, and it doesn't depend on the coil"""
    t = capture.t
    for name, ch in (("drive voltage", volts), ("primary current", amps)):
        if ch not in capture.channels:
            raise AnalysisError(f"Choose the channel with the {name}")
    v, i = capture.channels[volts], capture.channels[amps]
    s = capture.channels.get(sec) if sec else None
    t0, t1, cut_start, cut_end = find_pulse(t, v)
    quiet = t < t0 - 50e-6
    if quiet.sum() > 200:
        v, i = v - v[quiet].mean(), i - i[quiet].mean()
        s = s - s[quiet].mean() if s is not None else None
    tc, f, V, I, S, bus, duty = demodulate(t, v, i, s, t0, t1, progress=progress)
    if np.nansum((V * np.conj(I)).real) < 0:        # one of the probes is the other way round
        I = -I
    clipped = []
    for name, ch in (("drive voltage", volts), ("primary current", amps), ("secondary current", sec)):
        set_ = ((capture.meta.get("preamble") or {}).get(ch) or {}) if ch else {}
        if set_.get("yincrement") and capture.averaged == 1:
            raw = capture.channels[ch] / set_["yincrement"] + set_.get("yreference", 127) + set_.get("yorigin", 0) / set_["yincrement"]
            # ringing of the bridge may touch the edge now and then, the currents shouldn't
            if np.mean((raw >= 254) | (raw <= 0.5)) > (5e-3 if ch == volts else 5e-4):
                clipped.append(name)
    return {"t": tc, "f": f, "V": V, "I": I, "S": S, "bus": bus, "duty": duty, "t0": t0, "t1": t1,
            "cut_start": cut_start, "cut_end": cut_end, "rate": (len(t) - 1) / (t[-1] - t[0]), "clipped": clipped}


def find_strike(t, f, amps, volts):
    """A strike to ground: in about 0.2 mS the current drops and the frequency jumps up, and not because of the drive"""
    step = np.median(np.diff(t))
    n = max(2, int(round(0.25e-3 / step)))
    gap = max(1, int(round(0.15e-3 / step)))
    best, where = 0.12, None
    for j in range(n + gap + int(round(1e-3 / step)), len(t) - n - gap):        # not while it is still starting
        a, b = slice(j - gap - n, j - gap), slice(j + gap, j + gap + n)
        with np.errstate(all="ignore"):
            di = np.median(amps[b]) / np.median(amps[a]) - 1
            df = np.median(f[b]) / np.median(f[a]) - 1
            dv = np.median(volts[b]) / np.median(volts[a]) - 1
        if di < -0.06 and df > 0.002 and abs(dv) < 0.12 and -di + 3 * df > best:
            best, where = -di + 3 * df, j
    return where


def _align(capture, ph, amps):
    """The UD3's recording on the scope's time axis"""
    p = capture.pulse
    if not p or not p.get("amps"):
        return None
    tick = p.get("tick_ms", 0.1) * 1e-3
    rec = np.array(p["amps"], float)
    x = (np.arange(len(rec)) + 0.5) * tick
    good = np.isfinite(amps)
    best = None
    for shift in np.arange(-0.6e-3, 0.61e-3, 20e-6):
        on = np.interp(ph["t"][good], x + ph["t0"] + shift, rec, left=np.nan, right=np.nan)
        ok = np.isfinite(on)
        if ok.sum() < 20:
            continue
        a, b = on[ok], amps[good][ok]
        scale = (a @ b) / (a @ a + 1e-9)
        miss = np.sqrt(np.mean((scale * a - b) ** 2)) / (b.mean() + 1e-9)
        if best is None or miss < best[0]:
            best = (miss, shift, scale)
    if best is None:
        return None
    miss, shift, scale = best
    start = ph["t0"] + shift
    top = np.nanargmax(np.where(good, _smooth(amps, 9), np.nan))
    near = np.abs(x + start - ph["t"][top]) < 0.3e-3
    at_top = np.nanmedian(amps[max(0, top - 5):top + 6]) / max(np.median(rec[near]), 1) if near.any() else scale
    if abs(at_top - 1) > abs(scale - 1):
        scale = at_top
    return {"t": x + start, "amps": rec, "drive": np.array(p.get("drive") or [], float) / 100 * p.get("ramp_vmax", 0),
            "ramp_start": start + (p.get("start_len") or 0) * tick, "scale": scale, "misfit": miss,
            "same": miss < 0.25, "tick": tick}


def analyse(capture, ph, coil, length=None):
    """length: measured length of the spark at its longest, in metres"""
    c = coil_si(coil)
    t, f = ph["t"], ph["f"]
    log_i = np.log(np.abs(ph["I"]))
    slope = np.gradient(_smooth(log_i, 7), t)
    slope = np.where(np.isfinite(slope), slope, 0)
    r = invert(c, f, ph["V"], ph["I"], slope)

    # how far off can it be
    spread = {k: np.zeros(len(t)) for k in ("vtop", "p_spark", "c_spark", "r_spark", "p_in")}
    for name, rel, absolute in DOUBTS:
        if name in ("leak", "k", "cp") and c[name] <= 0 or name == "k" and c["leak"] > 0:
            continue
        r2 = invert({**c, name: c[name] * (1 + rel) + absolute}, f, ph["V"], ph["I"], slope)
        for k in spread:
            spread[k] += np.nan_to_num(r2[k] - r[k]) ** 2
    spread = {k: np.sqrt(x) for k, x in spread.items()}

    amps, volts = r["amps"], np.abs(ph["V"])
    strike = find_strike(t, f, amps, volts)
    strike_t = t[strike] if strike is not None else None
    growing = np.isfinite(f) & (t < (strike_t - 0.2e-3 if strike_t is not None else ph["t1"]))

    cap = _smooth(r["c_spark"], 5)
    unsure = spread["c_spark"] > 0.5 * np.abs(cap) + 1e-12      # too little spark to say anything
    real = growing & np.isfinite(cap) & (cap > 0) & (r["p_spark"] > 0) & ~unsure
    cpm, cpm_from = c["cpm"], "the coil's value"
    at = None
    if real.sum() > 10:
        idx = np.flatnonzero(real)
        at = idx[np.argmax(_smooth(np.where(real, cap, np.nan), 9)[idx])]
        if length and cap[at] > c["c0"]:
            cpm, cpm_from = (cap[at] - c["c0"]) / length, "the measured length"
    long_ = np.where(real, np.maximum(cap - c["c0"], 0) / cpm, np.nan) if cpm > 0 else np.full(len(t), np.nan)

    w = 2 * np.pi * f
    duty = _smooth(ph["duty"], 9)
    lead = (r["phase"] - np.pi / 2 * (1 - duty)) / w        # the leg that turns on, before the current crosses zero
    step = np.median(np.diff(t))
    energy = lambda p: np.cumsum(np.nan_to_num(p)) * step
    out = {**r, "t": t, "f": f, "volts": volts, "bus": _smooth(ph["bus"], 9), "duty": duty, "lead": lead,
           # the UD3's way of saying it: the bus voltage that gives this drive at full on-time
           "drive": np.pi / 4 * volts * np.cos(r["phase"]),
           "length": long_, "e_in": energy(r["p_in"]), "e_spark": energy(np.where(r["p_spark"] > 0, r["p_spark"], 0)),
           "spread": spread, "strike": strike, "strike_t": strike_t, "peak": at, "cpm": cpm, "cpm_from": cpm_from,
           "t0": ph["t0"], "t1": ph["t1"], "growing": growing, "real": real, "coil": c,
           "sec": np.abs(ph["S"]) if ph["S"] is not None else None, "sec_phasor": ph["S"]}
    out["ud3"] = _align(capture, ph, amps)
    out["zero"] = out["ud3"]["ramp_start"] if out["ud3"] and out["ud3"]["same"] else ph["t0"]
    out["fit"] = _power_law(out)
    out["warnings"] = _warnings(capture, ph, out)
    return out


def _power_law(r):
    """Spark power against length: P = a * length^n"""
    good = r["real"] & (r["length"] > 0.1) & (r["p_spark"] > 0)
    if r["peak"] is not None:
        good &= np.arange(len(good)) <= r["peak"]
    if good.sum() < 20:
        return None
    x, y = np.log(r["length"][good]), np.log(r["p_spark"][good])
    if x.max() - x.min() < np.log(2):       # needs a range
        return None
    n, a = np.polyfit(x, y, 1)
    return {"n": n, "a": np.exp(a), "from": np.exp(x.min()), "to": np.exp(x.max())}


def _warnings(capture, ph, r):
    out = []
    if ph["clipped"]:
        out.append("The scope ran out of range on: " + ", ".join(ph["clipped"]) + ". Use a bigger V/div.")
    if ph["cut_start"]:
        out.append("The capture starts in the middle of the pulse.")
    if ph["cut_end"]:
        out.append("The capture ends before the pulse does.")
    # harmonics of the bridge's square wave that fold back onto the working frequency
    f = r["f"][np.isfinite(r["f"])]
    worst = None
    for m in range(1, 4):
        for h in range(3, 40, 2):
            for side in (-1, 1):
                hit = np.abs(h * f + side * f - m * ph["rate"]) < 8e3
                if hit.sum() * np.median(np.diff(r["t"])) > 0.3e-3 and (worst is None or h < worst[0]):
                    worst = (h, np.median(f[hit]))
    if worst and worst[0] < 20:
        out.append(f"{ph['rate'] / 1e6:g} MSa/s is low: around {worst[1] / 1e3:.0f} kHz the {worst[0]}th harmonic of the "
                   f"bridge mixes in, up to {100 / worst[0]:.0f}% error there. More scope memory helps.")
    u = r["ud3"]
    if u and not u["same"]:
        out.append("The UD3's recording doesn't look like this pulse, so it is not shown.")
    elif u and abs(u["scale"] - 1) > 0.07:
        out.append(f"The scope reads {abs(u['scale'] - 1) * 100:.0f}% {'more' if u['scale'] > 1 else 'less'} primary "
                   "current than the UD3. Check the CT scaling, and for a ground loop.")
    if r["sec_phasor"] is not None:
        with np.errstate(all="ignore"):
            turn = np.angle(r["sec_phasor"] / r["i2_complex"])[r["growing"] & (r["t"] > r["zero"] + 2e-3)]
        turn = turn[np.isfinite(turn)]
        if len(turn) > 20:
            off = np.degrees(np.median(np.angle(np.exp(2j * turn)) / 2))      # either way round is fine
            if abs(off) > 15:
                out.append(f"The secondary current is {abs(off):.0f} degrees away from where the primary says it should be. "
                           "One of the current probes may be in a ground loop.")
    early = np.isfinite(r["f"]) & (r["t"] < r["t0"] + 1.5e-3) & (r["vtop"] < 25e3)
    if early.sum() > 5:
        y = r["y"][early] / (2 * np.pi * r["f"][early])
        off = np.median(y.imag)
        if abs(off) > 1e-12:
            out.append(f"Before the spark starts there seems to be {off * 1e12:+.1f} pF of spark. The secondary capacitance "
                       "or the inductances of the coil are a bit off.")
    return out


def summary(r):
    """[(text, value)] for the table"""
    rows = []
    add = lambda text, value: rows.append((text, value))
    zero = r["zero"]
    at = r["peak"]
    if r["strike_t"] is not None:
        add("Strike", f"{(r['strike_t'] - zero) * 1e3:.1f} mS")
    add("Pulse", f"{(r['t1'] - r['t0']) * 1e3:.1f} mS")
    good = np.isfinite(r["bus"])
    if good.sum() > 20:
        b = r["bus"][good]
        add("Bus", f"{np.median(b[:10]):.0f} to {np.median(b[-10:]):.0f} V")
    f = r["f"][np.isfinite(r["f"])]
    add("Frequency", f"{np.percentile(f, 99) / 1e3:.0f} to {np.percentile(f, 1) / 1e3:.0f} kHz")
    add("Highest primary current", f"{np.nanmax(_smooth(r['amps'], 5)):.0f} A")
    if r.get("flux") is not None:
        add("Highest core flux", f"{np.nanmax(_smooth(r['flux'], 5)) * 1e3:.0f} mT")
    if at is None:
        add("Spark", "too small to measure")
        return rows
    n = slice(max(0, at - 4), at + 5)
    mid = lambda key: float(np.nanmedian(r[key][n]))
    add("Longest spark at", f"{(r['t'][at] - zero) * 1e3:.1f} mS")
    length = mid("length")
    add("  Length", f"{length / INCH:.0f}\" ({length:.2f} m)" + ("" if r["cpm_from"] == "the measured length" else ", estimated"))
    add("  Top voltage", f"{mid('vtop') / 1e3:.0f} kV")
    add("  Frequency", f"{mid('f') / 1e3:.0f} kHz")
    add("  Primary current", f"{mid('amps'):.0f} A")
    add("  Power in", f"{mid('p_in') / 1e3:.1f} kW")
    add("  Power into the spark", f"{mid('p_spark') / 1e3:.1f} kW ({mid('p_spark') / mid('p_in') * 100:.0f}%)")
    add("  Spark", f"{mid('c_spark') * 1e12:.1f} pF, {mid('r_spark') / 1e3:.1f} k")
    add("  R / Xc", f"{mid('r_spark') / mid('x_spark'):.2f}")
    if length > 0.05:
        add("Power per metre", f"{mid('p_spark') / length / 1e3:.1f} kW/m")
        add("Energy into the spark", f"{r['e_spark'][at]:.0f} J ({r['e_spark'][at] / length:.0f} J/m)")
        add("Capacitance per metre", f"{r['cpm'] * 1e12:.1f} pF/m" + (" (measured)" if r["cpm_from"] == "the measured length" else " (from the coil)"))
        x = r["t"] - zero
        half = r["real"] & (np.arange(len(x)) <= at) & (r["length"] > 0.1 * length)
        if half.sum() > 20:
            speed = np.polyfit(x[half], r["length"][half], 1)[0]
            add("Growth", f"{speed * 10e-3:.2f} m per 10 mS")
            volts = np.polyfit(r["length"][half], r["vtop"][half], 1)
            add("Top voltage against length", f"{volts[1] / 1e3:.0f} kV {volts[0] * 0.3048 / 1e3:+.1f} kV per foot")
    if r["fit"]:
        add("Power against length", f"{r['fit']['a'] / 1e3:.1f} kW x length^{r['fit']['n']:.2f}")
    return rows


COLUMNS = (("t_ms", "t", 1e3), ("freq_kHz", "f", 1e-3), ("bus_V", "bus", 1), ("on_time", "duty", 1), ("bridge_V1", "volts", 1),
           ("drive_V", "drive", 1), ("primary_A", "amps", 1), ("secondary_A_calculated", "i2", 1), ("secondary_A_scope", "sec", 1),
           ("phase_deg", "phase", 180 / np.pi), ("turn_on_lead_ns", "lead", 1e9), ("power_in_kW", "p_in", 1e-3),
           ("power_spark_kW", "p_spark", 1e-3), ("loss_primary_kW", "p_pri", 1e-3), ("loss_secondary_kW", "p_sec", 1e-3),
           ("energy_in_J", "e_in", 1), ("energy_spark_J", "e_spark", 1), ("top_kV", "vtop", 1e-3), ("spark_pF", "c_spark", 1e12),
           ("spark_kohm", "r_spark", 1e-3), ("spark_Xc_kohm", "x_spark", 1e-3), ("length_m", "length", 1), ("flux_mT", "flux", 1e3))


def export_csv(r, path):
    """Time counts from the start of the ramp"""
    cols = [(name, (r[key] - (r["zero"] if key == "t" else 0)) * scale) for name, key, scale in COLUMNS if r.get(key) is not None]
    u = r["ud3"]
    if u and u["same"]:
        cols.append(("ud3_A", np.interp(r["t"], u["t"], u["amps"], left=np.nan, right=np.nan)))
        if len(u["drive"]) == len(u["t"]):
            cols.append(("ud3_drive_V", np.interp(r["t"], u["t"], u["drive"], left=np.nan, right=np.nan)))
    with open(path, "w", newline="", encoding="utf-8") as f:
        out = csv.writer(f)
        out.writerow([name for name, _ in cols])
        for row in zip(*(x for _, x in cols)):
            out.writerow(["" if not np.isfinite(x) else f"{x:.6g}" for x in row])


def main():
    if len(sys.argv) < 2:
        print(__doc__)
        return
    coils = load_coils()
    capture = Capture(sys.argv[1])
    name = sys.argv[2] if len(sys.argv) > 2 else next(iter(coils))
    if name not in coils:
        sys.exit(f"No coil called {name}. There is: {', '.join(coils)}")
    r = analyse(capture, phasors(capture, *capture.guess_channels()), coils[name], capture.label_length())
    print(f"{capture.label}, {name}")
    for text, value in summary(r):
        print(f"  {text:30s} {value}")
    for text in r["warnings"]:
        print("  !", text)


if __name__ == "__main__":
    main()
