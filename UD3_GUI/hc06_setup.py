"""Sets an HC-06 Bluetooth module to what the UD3 needs: 115200 baud, no parity, and a PIN of your own.

    venv\\Scripts\\python hc06_setup.py COM7

COM7 is a 3.3 V USB-TTL adapter wired straight to the module, NOT the module's Bluetooth port. The module must not be
paired to anything that is connected to it right now: its LED has to blink. Works for the two common kinds of HC-06.
"""
import sys
import time

import serial

BAUDS = (9600, 115200, 38400, 57600, 19200, 4800, 2400, 1200, 230400)
TARGET = 115200


def ask(port, text, ending):
    port.reset_input_buffer()
    port.write((text + ending).encode("ascii"))
    port.flush()
    time.sleep(1.2)                 # the old kind takes a pause of a second as the end of a command
    return port.read(port.in_waiting or 1).decode("ascii", "replace").strip()


def find(port, bauds=BAUDS):
    """-> (baud, line ending) or None"""
    for baud in bauds:
        port.baudrate = baud
        for ending in ("", "\r\n"):
            time.sleep(0.1)
            answer = ask(port, "AT", ending)
            print(f"  {baud:6d} baud{', with line ending' if ending else ''}: {answer!r}")
            if "OK" in answer:
                return baud, ending
    return None


def main():
    if len(sys.argv) != 2:
        sys.exit(__doc__)
    pin = input("New PIN, 4 digits (Enter = leave it as it is): ").strip()
    if pin and not (len(pin) == 4 and pin.isascii() and pin.isdigit()):
        sys.exit("The PIN has to be 4 digits")
    with serial.Serial(sys.argv[1], 9600, timeout=0.3, write_timeout=2) as port:
        print("Looking for the module...")
        found = find(port)
        if not found:
            sys.exit("No answer. Check: LED blinking, TXD and RXD crossed over, ground connected, "
                     "module not wired to the UD3 at the same time.")
        baud, ending = found
        if pin:
            answers = [ask(port, command, ending) for command in
                       ((f'AT+PSWD="{pin}"', f"AT+PSWD={pin}", f"AT+PIN{pin}") if ending else (f"AT+PIN{pin}",))]
            print("PIN:", answers)
            if not any("OK" in a.upper() for a in answers):
                print("The module did not confirm the PIN. Check it when you pair.")
        if baud != TARGET:
            print("Baud rate:", repr(ask(port, f"AT+UART={TARGET},0,0" if ending else "AT+BAUD8", ending)))
            time.sleep(1)
            if not find(port, (TARGET,)):
                print("No answer at 115200 yet. Switch the module off and on, then run this again.")
                sys.exit(1)
        print("Done: the module runs at 115200 baud.")


if __name__ == "__main__":
    main()
