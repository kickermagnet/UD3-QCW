"""Serial link to the UD3 console. No GUI code in here, so it can be used from scripts too.

    from ud3_link import UD3Link, ramp_from_breakpoints
    ud3 = UD3Link()
    ud3.connect("COM5")
    ud3.ask("vbus 100")
    ud3.send_ramp(ramp_from_breakpoints([(0, 10), (10, 80)]))
    ud3.ask("arm"); ud3.ask("fire")
    ud3.close()

In a script that uses "run", call ud3.alive() at least twice a second. The UD3 stops
pulsing one second after it last heard from us, and this class only keeps talking to
it while alive() is being called, so a hung program stops the coil.
"""
import itertools
import queue
import threading
import time
from concurrent.futures import Future
from dataclasses import dataclass, field

import serial
from serial.tools import list_ports

BAUD = 115200
PARITIES = (serial.PARITY_NONE, serial.PARITY_EVEN)     # depends on the UART component in the UD3 schematic
LEGACY_BAUDS = (2_000_000, 1_000_000)
TICK_MS = 0.1
MAX_POINTS = 1000
ALIVE_S = 0.7           # how long after alive() we keep the link up
KEEPALIVE_S = 0.1
LATE_S = 0.7            # a pulse that could not be sent within this time is not sent at all
SLOW_S = 0.03           # a round trip longer than this is Bluetooth: no long answers in one go, the module loses part of them
SETTINGS = (
    "start_freq", "start_cycles", "low_lead", "min_on", "start_current", "start_drive", "start_rise", "start_detect",
    "start_timeout", "start_miss", "lead_time", "ramp_vmax", "soft_current", "pri_l", "drive_delay", "max_qcw_current",
    "max_qcw_pw", "max_qcw_duty", "ct1_ratio", "ct1_burden", "ct2_ratio", "ct2_burden", "ps_scheme", "slr_fswitch",
    "batt_lockout_v", "temp1_max", "temp2_max", "temp1_setpoint", "ext_trig_enable", "max_tr_pw", "max_tr_prf",
    "max_tr_current", "min_tr_current", "max_tr_duty", "min_freq", "comm_mode",
)
SYNC_NAMES = ("lead_time", "start_freq", "ramp_vmax", "max_qcw_pw", "ct1_ratio", "max_qcw_duty", "drive_delay", "start_cycles")

TELEMETRY_FIELDS = (
    "ms", "bus_v", "batt_v", "batt_ca", "power_w", "temp1", "temp2", "bus_status",
    "bus_command", "bus_fault", "uvlo_ok", "armed", "running", "pulses", "limited", "vbus_set",
    "sat_point", "bus_start", "bus_end",     # last pulse: first point the bus was too low for (0 = none), bus in 0.1 V
    "soft_point", "i_peak",                  # last pulse: first point held back by soft_current (0 = none), peak in 0.1 A
    "start_len", "start_result",             # last pulse: ticks before the ramp began, and START_xxx below
    "freq_point", "freq_low",                # last pulse: point where min_freq ended it (0 = it didn't), lowest frequency in 0.1 kHz
)


START_LIT, START_MISSED, START_LOST = 1, 2, 3


class UD3Error(Exception):
    pass


class NoAnswer(UD3Error):
    pass


@dataclass
class Reply:
    ok: bool
    text: str                                   # what came after "ok" or "err"
    lines: list = field(default_factory=list)   # data lines before it
    damaged: bool = False                       # something arrived damaged meanwhile, so a line may be missing


def checksum(text):
    """CRC-8, polynomial 0x07, init 0. Same as crc8() in console.c"""
    crc = 0
    for c in text.encode("ascii"):
        crc ^= c
        for _ in range(8):
            crc = ((crc << 1) ^ 0x07) & 0xFF if crc & 0x80 else (crc << 1) & 0xFF
    return crc


def crc16(data):
    """CCITT, init 0xFFFF. Same as crc16() in qcw.c"""
    crc = 0xFFFF
    for byte in data:
        crc ^= byte << 8
        for _ in range(8):
            crc = ((crc << 1) ^ 0x1021) & 0xFFFF if crc & 0x8000 else (crc << 1) & 0xFFFF
    return crc


def ramp_from_breakpoints(points):
    """[(ms, percent), ...] -> bytes, one modulation value (1..255) per 100 uS."""
    points = sorted(points)
    n = round((points[-1][0] - points[0][0]) / TICK_MS)
    if not 1 <= n <= MAX_POINTS:
        raise UD3Error(f"A ramp has to be between 0.1 and {MAX_POINTS * TICK_MS:.0f} mS long")
    out = bytearray()
    seg = 0
    for i in range(n):
        t = points[0][0] + i * TICK_MS
        while seg < len(points) - 2 and t >= points[seg + 1][0]:
            seg += 1
        (t0, v0), (t1, v1) = points[seg], points[seg + 1]
        v = v1 if t1 <= t0 else v0 + (v1 - v0) * (t - t0) / (t1 - t0)
        out.append(max(1, min(255, round(v * 2.55))))
    return bytes(out)


class UD3Link:
    """Callbacks are called from the serial threads."""

    def __init__(self, on_telemetry=None, on_event=None, on_log=None, on_lost=None):
        self.on_telemetry = on_telemetry or (lambda t: None)
        self.on_event = on_event or (lambda text: None)
        self.on_log = on_log or (lambda direction, text: None)
        self.on_lost = on_lost or (lambda reason: None)
        self.version = ""
        self.vbus_max = 400
        self.damaged_lines = 0
        self.round_trip = 0         # seconds, measured when connecting
        self.slow = False           # Bluetooth
        self._port = None
        self._sync_names = itertools.cycle(SYNC_NAMES)
        self._write_lock = threading.Lock()
        self._generation = 0        # goes up on every e-stop, so older queued commands are dropped

    @property
    def firmware(self):
        """(4, 9), or (0, 0) if the version is not clear"""
        try:
            major, minor = self.version.split()[1].split(".")[:2]
            return int(major), int(minor)
        except (IndexError, ValueError):
            return 0, 0

    @property
    def connected(self):
        return self._port is not None

    def connect(self, name, baud=BAUD):
        """Leaves the UD3 disarmed with the charger off. Finds out by itself which parity the UD3 uses."""
        for parity in PARITIES:
            try:
                self._connect(name, baud, parity)
                return
            except NoAnswer:
                if parity == PARITIES[-1]:
                    raise
                time.sleep(0.2)     # Windows needs a moment before a port can be opened again

    def _connect(self, name, baud, parity):
        port = serial.Serial(name, baud, bytesize=8, parity=parity, stopbits=1, timeout=0.02, write_timeout=2)
        self._port = port
        self._unsure = False        # an answer may still be on its way, see _sync()
        self._strict = False        # becomes True once the UD3 has been told to send checksums
        self._commands = queue.Queue()
        self._background = queue.Queue()
        self._replies = queue.Queue()
        self._running = True
        self.alive()
        self._threads = [threading.Thread(target=f, daemon=True) for f in (self._reader, self._writer)]
        for t in self._threads:
            t.start()
        try:
            self._write(b"\x1b")            # stop everything and clear any half typed line
            time.sleep(0.15)
            for timeout in (0.4, 1.0, 2.0):     # the first exchange over Bluetooth can take long
                self._unsure = False
                try:
                    self.ask("echo 0", timeout=timeout)
                    break
                except UD3Error:
                    if timeout == 2.0:
                        raise NoAnswer("No answer from the UD3")
            self._strict = True
            self._unsure = True         # more than one answer to that can be on its way
            self.version = self.ask("ver").text
            self.slow = self.round_trip > SLOW_S or any(
                p.device == name and "BTHENUM" in (p.hwid or "").upper() for p in list_ports.comports())
            for word in self.version.split():
                if word.startswith("vbus_max="):
                    self.vbus_max = int(word[9:])
        except Exception:
            self.close()
            raise

    def close(self):
        port = self._port
        if port is None:
            return
        try:
            self._write(b"\x1b")
            self._write(b"echo 1\r")        # leave it usable from a terminal
            port.flush()
        except (serial.SerialException, OSError):
            pass
        self._shutdown()

    def _shutdown(self):
        self._running = False
        port, self._port = self._port, None
        for t in self._threads:
            if t is not threading.current_thread():
                t.join(1)
        if port:
            try:
                port.close()
            except (serial.SerialException, OSError):
                pass
        self._drop_queued("Not connected")

    def _lost(self, reason):
        if self._running:
            self._shutdown()
            self.on_lost(reason)

    def alive(self):
        self._alive_until = time.monotonic() + ALIVE_S

    def estop(self):
        """Jumps the queue. Nothing that was queued before it is sent after it."""
        self._generation += 1
        self._write(b"\x1b")

    def _write(self, data):
        port = self._port
        if port is None:
            raise UD3Error("Not connected")
        with self._write_lock:
            port.write(data)

    # commands -----------------------------------------------------------

    def send(self, text, timeout=1.0, background=False, sink=None):
        """Queue a command, returns a Future for the Reply. Also takes a list of commands that may be repeated without
        harm, as one job. The Reply then has the lines of all, and is not ok if one wasn't.
        background: lets everything else go first. A list then stops early when something else is waiting.
        sink: for a list. Gets (what came after "ok", line) for every data line, also when the job fails halfway. The
        first is None if the "ok" was lost."""
        future = Future()
        if self._port is None:
            future.set_exception(UD3Error("Not connected"))
        else:
            expires = time.monotonic() + LATE_S if isinstance(text, str) and text.split()[:1] in (["fire"], ["run"]) else None
            (self._background if background else self._commands).put((self._generation, text, timeout, future, sink if background else expires))
        return future

    def ask(self, text, timeout=1.0):
        """Send a command and wait. Raises UD3Error if the UD3 refuses it."""
        reply = self.send(text, timeout).result(timeout * 4 + 5)
        if not reply.ok:
            raise UD3Error(f"{text.split()[0]}: {reply.text}")
        return reply

    @staticmethod
    def ramp_commands(points):
        cmds = [f"rl {i} {points[i:i + 40].hex().upper()}" for i in range(0, len(points), 40)]
        return cmds + [f"rc {len(points)} {crc16(points):04X}"]

    def send_ramp(self, points):
        *lines, last = self.ramp_commands(points)
        self.send(lines).result(30)
        self.ask(last)

    # threads ------------------------------------------------------------

    def _drop_queued(self, why):
        for waiting in (self._commands, self._background):
            while not waiting.empty():
                waiting.get_nowait()[3].set_exception(UD3Error(why))

    def _keepalive(self):
        now = time.monotonic()
        if now < self._alive_until and now - self._last_ka >= KEEPALIVE_S:
            self._last_ka = now
            self._write(b" ")       # a space on an empty line is ignored, but counts as a sign of life

    def _writer(self):
        self._last_ka = 0
        try:
            while self._running:
                self._keepalive()
                try:
                    generation, text, timeout, future, expires = self._commands.get(timeout=0.02)
                    sink = None
                except queue.Empty:
                    try:
                        generation, text, timeout, future, sink = self._background.get_nowait()
                        expires = None
                    except queue.Empty:
                        continue
                if generation != self._generation:
                    future.set_exception(UD3Error("Cancelled by the emergency stop"))
                    continue
                try:
                    if isinstance(text, list):
                        future.set_result(self._transact_list(generation, text, timeout, sink))
                    else:
                        future.set_result(self._transact(generation, text, timeout, expires))
                except UD3Error as e:
                    future.set_exception(e)
        except (serial.SerialException, OSError) as e:
            self._lost(str(e))

    def _patience(self):
        """How long an answer that isn't lost can take"""
        return max(0.25, 4 * self.round_trip)

    def _sync(self):
        """Answers don't say which command they belong to. After one that was late, every answer would be taken for that
        of the next command. So ask for something that can be recognised, and throw away everything before it."""
        for attempt in range(1, 7):
            name = next(self._sync_names)
            # short at first, a command may be waiting. When connecting, the module may still need to wake up
            wait = min(1.5, self._patience() * attempt) if self.round_trip else 1.5
            text = f"get {name}"
            self._write(f"{text}*{checksum(text):02X}\r".encode("ascii"))
            started = time.monotonic()
            seen = False
            while time.monotonic() < started + wait:
                if not self._running:
                    raise UD3Error("Not connected")
                self._keepalive()
                try:
                    line = self._replies.get(timeout=0.02)
                except queue.Empty:
                    continue
                if line.startswith(f"P,{name},"):
                    seen = True
                elif seen and line == "ok":
                    self.round_trip = time.monotonic() - started
                    self._unsure = False
                    return
        raise UD3Error("No answer from the UD3")

    def _transact(self, generation, text, timeout, expires=None):
        if self._unsure:
            self._sync()
        damaged = self.damaged_lines
        for _ in range(3):
            while not self._replies.empty():        # leftovers from a command that timed out
                self._replies.get_nowait()
            if generation != self._generation:
                raise UD3Error("Cancelled by the emergency stop")
            if expires and time.monotonic() > expires:
                raise UD3Error("Not fired: the link was busy for too long. Try again")
            self.on_log(">", text)
            self._write(f"{text}*{checksum(text):02X}\r".encode("ascii"))
            lines = []
            deadline = time.monotonic() + timeout
            while True:
                if not self._running:
                    raise UD3Error("Not connected")
                if time.monotonic() > deadline:
                    self._unsure = True
                    raise UD3Error(f"{text.split()[0]}: no answer")
                self._keepalive()
                try:
                    line = self._replies.get(timeout=0.02)
                except queue.Empty:
                    continue
                word, _, rest = line.partition(" ")
                if word in ("ok", "err"):
                    break
                lines.append(line)
            # these mean the command arrived damaged and was not carried out, so it is safe to repeat
            if not (word == "err" and rest in ("checksum", "line noise", "line too long")):
                return Reply(word == "ok", rest, lines, self.damaged_lines != damaged)
        raise UD3Error(f"{text.split()[0]}: too much noise on the serial link")

    def _transact_list(self, generation, lines, timeout, sink=None):
        """Doesn't wait for one answer before sending the next line, which over Bluetooth is where the time goes.
        Two at a time: the UD3 has room for 256 bytes, and a Bluetooth module loses data when more answers come together."""
        if self._unsure:
            self._sync()
        while not self._replies.empty():
            self._replies.get_nowait()
        if sink is not None:
            timeout = min(timeout, self._patience())
        sent = answered = 0
        again = []
        result = Reply(True, "")
        pending = []
        deadline = time.monotonic() + timeout
        while answered < len(lines):
            if generation != self._generation or not self._running:
                self._unsure = True
                raise UD3Error("Cancelled by the emergency stop" if self._running else "Not connected")
            if sink is not None and not self._commands.empty():
                if sent == answered:
                    return result               # the rest is asked for again later
            elif sent < len(lines) and sent - answered < 2:
                self.on_log(">", lines[sent])
                self._write(f"{lines[sent]}*{checksum(lines[sent]):02X}\r".encode("ascii"))
                sent += 1
                continue
            if time.monotonic() > deadline:
                self._unsure = True
                if sink is not None:
                    sink.extend((None, line) for line in pending)
                raise UD3Error(f"{lines[answered].split()[0]}: no answer")
            self._keepalive()
            try:
                line = self._replies.get(timeout=0.02)
            except queue.Empty:
                continue
            word, _, rest = line.partition(" ")
            if word not in ("ok", "err"):
                result.lines.append(line)
                pending.append(line)
                continue
            if word == "ok":
                result.text = rest
                if sink is not None:
                    sink.extend((rest, line) for line in pending)
            else:
                again.append(lines[answered])
            pending = []
            answered += 1
            deadline = time.monotonic() + timeout
        for text in again if sink is None else ():
            reply = self._transact(generation, text, timeout)
            result.lines += reply.lines
            if not reply.ok:
                result.ok, result.text = False, reply.text
            elif result.ok:
                result.text = reply.text
        return result

    def _reader(self):
        pending = b""
        try:
            while self._running:
                pending += self._port_read()
                *lines, pending = pending.split(b"\n")
                for raw in lines:
                    self._handle_line(raw.strip(b"\r"))
        except (serial.SerialException, OSError, TypeError) as e:
            self._lost(str(e))

    def _port_read(self):
        port = self._port
        return port.read(port.in_waiting or 1) if port else b""

    def _handle_line(self, raw):
        text = raw.decode("ascii", "replace")
        body, star, check = text.rpartition("*")
        if star:
            try:
                good = int(check, 16) == checksum(body)
            except (ValueError, UnicodeEncodeError):
                good = False
            if not good:
                self.damaged_lines += 1
                return
            text = body
        elif self._strict:
            self.damaged_lines += bool(text)
            return
        if text.startswith("T,"):
            values = text[2:].split(",")
            if len(values) >= 16:       # older firmware sends fewer, newer may send more
                self.on_telemetry(dict(zip(TELEMETRY_FIELDS, map(int, values))))
        elif text.startswith("! "):
            self.on_log("<", text)
            self.on_event(text[2:])
        elif text:
            self.on_log("<", text)
            self._replies.put(text)


def switch_legacy_to_console(name):
    """Ask a UD3 that is running the binary protocol to change to the console."""
    for baud, parity in ((b, p) for b in LEGACY_BAUDS for p in PARITIES):
        try:
            with serial.Serial(name, baud, parity=parity, write_timeout=1) as port:
                for channel in range(16):
                    port.write(bytes([0x80 | channel, 0x08]) + b"UD3")
                port.flush()
                time.sleep(0.05)
        except (serial.SerialException, OSError, ValueError):
            continue        # not every adapter can do these rates
