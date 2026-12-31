# UD3: Universal DRSSTC and QCW driver

Board, firmware, PC software and a phone app for a Tesla coil driver built around a PSoC 5LP. This version is about QCW
coils: long, straight sparks from a drive that ramps up over 10 to 20 mS.

![The PC software, connected to a simulated UD3](docs/gui.png)

*The PC software, connected to a simulated UD3. The dotted line is the drive, the green one the primary current. Left
of 0 the UD3 waits for a spark, at 0 the ramp starts.*

## Danger

This drives a bridge from up to 400 V DC with a lot of energy in the bus capacitor. It can kill you, also after it is
switched off. Sparks can start fires and destroy electronics nearby. Every stop in this software goes through a cable
or radio link and a processor: always have a hardwired way to cut the power that does not depend on any of them.
Use it at your own risk.

## What it does

- Phase-shifted H-bridge that follows the current zero crossings of the primary
- Ramps in volts of drive, corrected 10,000 times a second for the bus voltage. Up to 100 mS, drawn with the mouse
- Two primary current limits: a hardware one that skips cycles, and a soft one that trims the phase shift
- Phase-shifted start, and a ramp that waits until a spark has formed
- Records current and drive of a pulse and sends them to the PC
- SLR charger for the bus, set over serial
- Plain text serial console with settings in eeprom, and firmware updates over the same cable
- The older binary protocol for DRSSTC mode and existing control boxes

## What is here

| | |
|---|---|
| `Firmware/UD3.cywrk` | PSoC Creator 4.4 workspace |
| `Firmware/UD3_4.cydsn` | The firmware and its schematic. [CONSOLE.md](Firmware/UD3_4.cydsn/CONSOLE.md) is the manual: commands, settings, how everything works |
| `Firmware/UD3_Bootloader.cydsn` | Serial bootloader |
| `Hardware/UD3B` | The board, revision B. Open `UD3B.kicad_pro` in KiCad 10 or newer |
| `UD3_GUI` | PC software in Python. [README](UD3_GUI/README.md) |
| `UD3_Android` | Phone app over Bluetooth. [README](UD3_Android/README.md) |

## Status

Firmware 4.8, December 2026.

| | |
|---|---|
| QCW with ramps, soft current limit, firmware updates, PC software | Tested on a coil with a 400 V bus, sparks to about 67" (1.7 m) |
| Phase-shifted start and waiting for a spark | Tested on the same coil, up to a 400 V bus |
| Phone app | **Not tested on a real phone or Bluetooth module yet**, only against a simulated UD3 |
| DRSSTC mode over the binary protocol | Not tested since the QCW changes |

The defaults are for one particular coil. Do not fire at a high bus voltage before setting your own CT ratio and burden,
current limits, `start_freq`, `lead_time` and `drive_delay`.

## The board

- The MCU is the **CY8C5868AXI-LP032**
- C100 and C101 are not on the board: they are soldered directly to the pin headers
- Each Vsns input needs an external 500K resistor. The notes in the schematic have more on external parts

## Building the firmware

The project is for the CY8C5868AXI-LP032. You need PSoC Creator 4.4 (Windows) and a PSoC 5LP programmer.

1. Open `Firmware/UD3.cywrk`
2. Build **UD3_Bootloader first**. UD3_4 needs its `.hex` and `.elf`, and these are not in the repository
3. Build UD3_4. PSoC Creator makes the `Generated_Source` folder by itself
4. Program UD3_4 once with the programmer. That includes the bootloader
5. From then on the PC software can update it: Firmware > Update UD3 firmware, with
   `UD3_4.cydsn/CortexM3/ARM_GCC_541/Debug/UD3_4.cyacd`

If you build the bootloader again, program UD3_4 with the programmer again.

## Running the PC software

Install Python 3.10 or newer and start `UD3_GUI/run_gui.bat`. The first start downloads what it needs. On other
systems: `pip install -r requirements.txt`, then `python ud3_gui.py`. The serial port runs at 115200 baud, 8N1. The
software can also control Rigol DS1000Z and DS4000 scopes over LAN.

For the first shots follow "First session in a terminal" in [CONSOLE.md](Firmware/UD3_4.cydsn/CONSOLE.md): inverter supply
off until the gate drive looks right on a scope, then a low bus voltage.

## License

MIT, see [LICENSE](LICENSE). The exception is `device.h`, which PSoC Creator makes and which falls under Cypress's own
terms. The same goes for the component code that PSoC Creator generates when you build.
