"""Updates the UD3 firmware over the serial port, through the Cypress bootloader in the PSoC.

    python ud3_flash.py COM5 UD3_4.cyacd

Speaks the Cypress bootloader protocol (basic summation checksum). An update that is interrupted leaves the
bootloader waiting, so it can simply be started again.
"""
import struct
import sys
import time
from dataclasses import dataclass

import serial

from ud3_link import BAUD, PARITIES

SOP, EOP = 0x01, 0x17
VERIFY_CHECKSUM, FLASH_SIZE, SYNC, SEND_DATA, ENTER, PROGRAM_ROW, VERIFY_ROW, EXIT = (
    0x31, 0x32, 0x35, 0x37, 0x38, 0x39, 0x3A, 0x3B)
STATUS = {0x03: "length error", 0x04: "data error", 0x05: "unknown command", 0x08: "checksum error",
          0x09: "wrong flash array", 0x0A: "wrong row number", 0x0C: "application is not valid", 0x0F: "unknown error"}
CHUNK = 48              # the UART buffers in the bootloader are 64 bytes, a packet adds 7 to 10
ROW_TRIES = 8
METADATA_ROW = (3, 255)     # CY8C5868: 4 arrays of 256 rows


class FlashError(Exception):
    pass


class NoReply(FlashError):
    pass


@dataclass
class Row:
    array: int
    number: int
    data: bytes


def summation(data):
    return -sum(data)


def row_checksums(data):
    """What the bootloader may answer for a good row. In the metadata row, the last one in flash, it leaves out
    the 'active' and 'verified' bytes, 0x10 and 0x11 from the start of the last 64 bytes of the 256."""
    return {summation(data) & 0xFF, summation(data[:208] + data[210:]) & 0xFF}


def load_cyacd(path):
    """Returns (silicon id, silicon revision, rows). Every line is checked."""
    try:
        with open(path, encoding="ascii") as f:
            lines = [line.strip() for line in f if line.strip()]
        header = bytes.fromhex(lines[0])
        silicon, revision, checksum_type = struct.unpack(">IBB", header)
    except (OSError, ValueError, IndexError, struct.error) as e:
        raise FlashError(f"This is not a .cyacd file: {e}")
    if checksum_type != 0:
        raise FlashError("Set 'Packet checksum type' in the Bootloader component to 'Basic summation'")
    rows = []
    for n, line in enumerate(lines[1:], 2):
        try:
            record = bytes.fromhex(line.lstrip(":"))
            array, number, length = struct.unpack(">BHH", record[:5])
        except (ValueError, struct.error):
            raise FlashError(f"Line {n} of the file is damaged")
        if len(record) != length + 6 or sum(record) & 0xFF:
            raise FlashError(f"Line {n} of the file is damaged")
        rows.append(Row(array, number, record[5:-1]))
    if not rows:
        raise FlashError("There is no firmware in this file")
    return silicon, revision, rows


class Bootloader:
    def __init__(self, port):
        self.port = port

    def send(self, command, data=b""):
        packet = struct.pack("<BBH", SOP, command, len(data)) + data
        self.port.reset_input_buffer()
        self.port.write(packet + struct.pack("<HB", summation(packet) & 0xFFFF, EOP))

    def ask(self, command, data=b"", timeout=1.0):
        self.send(command, data)
        reply, end = b"", time.monotonic() + timeout
        while time.monotonic() < end:
            reply += self.port.read(self.port.in_waiting or 1)
            start = reply.find(SOP)
            if start < 0:
                continue
            reply = reply[start:]
            if len(reply) < 4:
                continue
            status, length = struct.unpack("<BH", reply[1:4])
            if length > 300:            # not a packet, look for the next start byte
                reply = reply[1:]
                continue
            if len(reply) < length + 7:
                continue
            body, check, eop = reply[:length + 4], *struct.unpack("<HB", reply[length + 4:length + 7])
            if eop != EOP or check != summation(body) & 0xFFFF:
                reply = reply[1:]
                continue
            if status:
                raise FlashError(f"The bootloader reports: {STATUS.get(status, hex(status))}")
            return body[4:]
        raise NoReply("No answer from the bootloader")

    def ask_again(self, command, data=b"", timeout=1.0):
        """For questions that can be repeated without harm."""
        for _ in range(4):
            try:
                return self.ask(command, data, timeout)
            except NoReply:
                pass
        return self.ask(command, data, timeout)

    def leave(self):
        """Start the new firmware. EXIT has no answer, so see if the bootloader is still talking."""
        for _ in range(5):
            self.send(EXIT)
            time.sleep(0.5)
            try:
                self.ask(ENTER, timeout=0.3)
            except FlashError:
                return

    def write_row(self, row):
        """Whole row again if anything goes wrong: a repeated packet could end up in the buffer twice."""
        parts = [row.data[i:i + CHUNK] for i in range(0, len(row.data), CHUNK)]
        address = struct.pack("<BH", row.array, row.number)
        problem = None
        for attempt in range(ROW_TRIES):
            try:
                if attempt:
                    time.sleep(0.2)
                    self.send(SYNC)     # empties its buffer. Has no answer
                    time.sleep(0.1)
                for part in parts[:-1]:
                    self.ask(SEND_DATA, part)
                self.ask(PROGRAM_ROW, address + parts[-1])
                good = row_checksums(row.data) if (row.array, row.number) == METADATA_ROW else {summation(row.data) & 0xFF}
                if self.ask(VERIFY_ROW, address)[0] in good:
                    return
                problem = "it reads back wrong"
            except FlashError as e:
                problem = e
        raise FlashError(f"Row {row.number} could not be written: {problem}. "
                         "The bootloader is still there, just start the update again")


def request_bootloader(port):
    """Gets a running UD3 into its bootloader, or finds one that is already waiting. Returns the ENTER reply."""
    boot = Bootloader(port)
    try:
        return boot, boot.ask(ENTER, timeout=0.3)       # already waiting, or just powered up
    except FlashError:
        pass
    # the unfinished packet above has to be cleared out of the console first: ESC does that, and stops the coil
    port.write(b"\x1b")
    time.sleep(0.15)
    port.reset_input_buffer()
    port.write(b"bootload\r")
    text, end = b"", time.monotonic() + 0.7
    while time.monotonic() < end and b"ok" not in text:
        text += port.read(port.in_waiting or 1)
        if b"err " in text and b"\n" in text.split(b"err ", 1)[1]:
            message = text.split(b"err ", 1)[1].split(b"\n")[0].split(b"*")[0].decode("ascii", "replace").strip()
            if message.startswith("unknown command"):
                message = "the firmware in it is too old and has no bootload command. Program it once with the programmer"
            raise FlashError(f"The UD3 refused: {message}")
    if b"ok" not in text:
        raise NoReply("No answer")
    end = time.monotonic() + 4
    while True:
        try:
            return boot, boot.ask(ENTER, timeout=0.3)
        except NoReply:
            if time.monotonic() > end:
                raise FlashError("The UD3 restarted, but its bootloader does not answer. "
                                 "Check that the UART in the bootloader project has the same settings as the UD3")


def flash(port_name, path, progress=lambda done, total, text: None):
    silicon, revision, rows = load_cyacd(path)
    progress(0, len(rows), "Looking for the UD3")
    for parity in PARITIES:
        port = serial.Serial(port_name, BAUD, parity=parity, timeout=0.02, write_timeout=2)
        try:
            boot, reply = request_bootloader(port)
        except NoReply:
            port.close()
            if parity == PARITIES[-1]:
                raise FlashError("No answer from the UD3")
            time.sleep(0.2)
            continue
        except Exception:
            port.close()
            raise
        break
    with port:
        found, found_revision = struct.unpack("<IB", reply[:5])
        if (found, found_revision) != (silicon, revision):
            raise FlashError(f"This file is for another chip ({silicon:08X} rev {revision}, "
                             f"the UD3 has {found:08X} rev {found_revision}). Nothing was changed")
        limits = {}
        for row in rows:                # check everything before the first write
            if row.array not in limits:
                limits[row.array] = struct.unpack("<HH", boot.ask_again(FLASH_SIZE, bytes([row.array])))
            first, last = limits[row.array]
            if not first <= row.number <= last:
                raise FlashError("This file does not fit the bootloader in the UD3. Was the bootloader project changed? "
                                 "Then program it once with the programmer. Nothing was changed")
        for i, row in enumerate(rows):
            boot.write_row(row)
            progress(i + 1, len(rows), f"Writing row {i + 1} of {len(rows)}")
        if boot.ask_again(VERIFY_CHECKSUM, timeout=3)[0] == 0:
            raise FlashError("The new firmware does not check out. The bootloader is still there, start the update again")
        boot.leave()


def main():
    if len(sys.argv) != 3:
        print("usage: python ud3_flash.py COM5 UD3_4.cyacd")
        return 2
    try:
        flash(sys.argv[1], sys.argv[2], lambda done, total, text: print(f"\r{text}          ", end="", flush=True))
    except (FlashError, serial.SerialException, OSError) as e:
        print(f"\nFailed: {e}")
        return 1
    print("\nDone, the UD3 is starting the new firmware")
    return 0


if __name__ == "__main__":
    sys.exit(main())
