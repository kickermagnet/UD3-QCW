# UD3 serial console

Serial settings: **115200 baud, 8 data bits, 1 stop bit**, no flow control. The parity is whatever the UART
component in the schematic is set to: NONE since December 2026, EVEN before that. The GUI tries both.
A terminal, a Bluetooth module and the control box have to be set to match.

## Files

| File | What it does |
|---|---|
| `console.c/.h` | Command line, settings table, telemetry |
| `qcw.c/.h` | Plays the stored ramp from a 100 uS tick, rep rate, arm/stop logic |
| `UART1.c` | Old binary protocol, and `comm_set_mode()` which switches between the two |
| `UD3config.h` | `COMM_MODE_DEFAULT`, `CONSOLE_BAUD`, `VBUS_BOOT_DEFAULT`, `VBUS_SET_MAX` |

## First session in a terminal

Leave the inverter supply off until the gate drive looks right on the scope.

```
status
get                          list every setting with its limits
set ps_scheme 1              SLR boost charger
set batt_lockout_v 42        pick this for your battery. 0 = no low battery fault
save
ramp 10 50 8                 10% to 50% in 8 mS
arm
fire                         one pulse
rep 2
run 5                        hold the space bar while it runs
disarm
```

For bus voltage: `vbus 100`, then `bus on`.

## Commands

| Command | |
|---|---|
| ESC or Ctrl-C | **Emergency stop**: pulses off, disarm, charger off. Works at any moment |
| `status` | Everything at a glance |
| `vbus [V]` | Bus setpoint, 20 to 400. Always 50 after a reboot. Can be changed while running |
| `bus on`, `bus off` | Charger |
| `clear` | Clear a fault. The bus goes to off |
| `ramp start end rise [hold]` | Linear ramp, in % of `ramp_vmax` and mS, 100 mS at most |
| `rep [Hz]` | 0.1 to 100 |
| `arm`, `disarm` | |
| `fire` | One pulse |
| `run [n]` | n pulses, or until stopped |
| `stop` | Stop pulsing, stay armed |
| `get [name]`, `set name value` | Settings. `set` needs the coil disarmed |
| `save` | Write changed settings to eeprom |
| `telem mS` | Telemetry line every so many mS, 0 = off |
| `legacy` | Binary protocol until reboot |
| `bootload` | Restart to receive new firmware. Refused while the bus is over 60 V |
| `reboot`, `ver`, `help` | |

## What the ramp means (from 4.6)

A ramp is a drive voltage, not an on-time. 100% is the drive that a bus of `ramp_vmax` volts gives at full on-time.
Every 100 uS the UD3 takes the ramp value and the measured bus voltage and works out the phase shift that gives
that drive. It allows for the current lagging the bridge more when the on-time is short.

- The bus drooping during a pulse, or sitting at a different voltage, does not change the drive
- When the ramp asks for more than the bus has, the bridge stays at full on-time. `status` and the GUI show from where
- Set `ramp_vmax` a bit under the bus voltage at the end of a pulse. With a 50 V bus that ended at 44.5 V: 44
- A higher bus with the same `ramp_vmax` gives more reserve, not a bigger spark. Raise `ramp_vmax` for that
- `drive_delay` is the delay between the comparators and the bridge: `lead_time` minus the lead you see on the scope,
  from the bridge switching to the current crossing zero. It only has to be measured once, not again for
  each `lead_time`. 20 nS wrong is a few % of drive at the low end of the ramp and next to nothing at the top
- The phase shift moves in steps of 15.6 nS, worth 1 to 2% of the bus voltage each. About every 15 uS the UD3 switches
  between two neighbouring steps so that the average is right (from 4.7)
- The `start_cycles` at the beginning of a pulse are at full on-time, unless the schematic has START_OSC (see below)

**From 4.12 the drive is closer to what the ramp says.** Before, the UD3 took half a period 6 clocks too short and did not
know that the bridge stays on 2.5 clocks longer than it is told. On a scope, a ramp point gave up to 25 V too much at the low end with a
400 V bus, was right around a third of the bus voltage and was about 5% low near the top. Ramps drawn with an older version start
weaker and end a little stronger. `start_detect` and `start_drive` are in the same volts, so check the start again.

It controls voltage. The primary current still depends on the tuning and the load. In the binary protocol the control box's 255 is all the bus can give, without this compensation.

## How a pulse starts (from 4.8)

Before 4.8 every pulse began with `start_cycles` at full on-time, and then the ramp. Two things made the coil jump up:
those cycles, and the shortest on-time, which still puts a lot of drive into a coil without a spark (45 A with the ramp
at zero and a 400 V bus, measured on 2026-12-30).

**Lower drive.** `min_on` is the shortest on-time. For less drive than that gives, the bridge now switches on sooner, up
to `low_lead` nS, so that part of the pulse works against the current. Raise `low_lead` in steps of 20 until the
current at a very low ramp stops coming down. Too much and the bridge can get half a cycle out of step. Then the current
goes up when it should go down, the UD3 ends the pulse and reports "lost sync".
Leave `min_on` at 15: the DMA that updates the phase shift lands at about 10 clocks after the bridge switches, and an
on-time that is just passing that point can make a leg switch twice.

**Waiting for the spark.** With `start_current` above 0 the ramp waits:

1. The current limit works at half of `start_current` for 0.8 mS, then goes up to all of it in `start_rise`. The drive has
   its own ceiling that rises to `start_drive` volts in the same time, whatever the current limit does
2. Without a spark, the drive against the current is a straight line. The UD3 measures that line during the first part
3. A spark takes power, so the drive ends up above the line. More than `start_detect` volts for 0.2 mS starts the ramp at
   its first point. The drive does not go below what it was at that moment until the ramp gets there
4. No spark within `start_timeout`: `start_miss` 0 ends the pulse, 1 starts the ramp anyway

| Setting | Default | |
|---|---|---|
| `start_current` | 0 (off) | A. Has to be more than the current at which a spark forms, and half of it has to be less |
| `start_rise` | 30 | x0.1 mS |
| `start_drive` | 80 | V |
| `start_detect` | 8 | V. Too low: the ramp starts without a spark. Too high: sparks are missed |
| `start_timeout` | 60 | x0.1 mS. Counts for `max_qcw_pw` and `max_qcw_duty` |
| `start_miss` | 0 | |

**`start_cycles`.** With 0 the bridge is on for about half a cycle and from then on follows the current. That suits a
coil with one resonance. A coil with a primary tank has two, and may need the cycles at `start_freq` to end up at
the right one.

### START_OSC: a start with the phase shifted from the first cycle

PWMB keeps the time during `start_cycles`, so it can not shift the phase at the same moment. With one more PWM in the
schematic it can. The firmware sees by itself whether it is there. In TopDesign:

1. To make room, delete `QCW_duty_limiter`, its clock `Clock_18`, and the interrupts `qcw_end` and `qcw_dl_ovf`. From 4.8
   the firmware does not use them
2. Add a **PWM** component named exactly `START_OSC`: UDB, 8 bit, one output, compare type **Less**, period 40,
   compare 1, dead band off, no trigger or kill, enable mode software only. `clock` to PWMCLK, `reset` to `pwm_reset`
3. The multiplexer that `switch_to_fb` controls, with `PWMB_trig` on input 0 and `ZCD_pulse` on input 1: input 0 comes
   from the `pwm` output of `START_OSC` instead
4. The 3-input AND of `switch_to_fb`, `QCW_enable_sig` and `ST` (it resets PWMB and requests `PWMB_PSB_DMA`): replace
   `switch_to_fb` by a logic 1
5. The 2-input AND that lets `PWMB_trig` into `HT`: its other input comes from two flip-flops in a row, clocked by
   the `nrq` of `PWMB_PSB_DMA`. Replace that input by `QCW_enable_sig` and delete the two flip-flops

DRSSTC mode keeps working the way it did: `QCW_enable_sig` is 0 there. Set `start_cycles` to 2 and check the gate drive
at a low bus voltage first.

## Current limits (from 4.7)

There are two, and they work on their own:

- `max_qcw_current` is the hard one: a comparator that skips cycles. It works without the processor
- `soft_current` is the soft one: about every 15 uS it compares the measured current with the setting and trims the
  phase shift to hold it there. When the current drops, the ramp takes over again. Set it above `max_qcw_current` to
  switch it off. It is not used with the binary protocol

The soft limit can only take away drive, never add to what the ramp asks for. It can not do anything about the
`start_cycles`. `pri_l` is the primary inductance and sets how hard it
reacts. Too high a value makes it nervous, too low makes it slow. It measures with `ADC_DelSig` on the `CTout` pin:
12 bits, continuous, input buffer bypassed, and one of these input ranges:

- Vssa to 2.5 V (2*Vdda/4), about 180000 samples per second. Reacts quickest. With 200 turns and 3.3 ohm it measures up
  to about 160 A, so it suits a hard limit up to about 150 A
- Vssa to Vdda, 68750 samples per second, the most that this range allows. Good for twice the current

 The current comes from
`ct1_ratio` and `ct1_burden`, taking it to be a sine wave.

`log` or `log first count` (from 4.9, for Bluetooth) sends the current and the drive during the last pulse, one point per 100 uS: `D,offset,hex` lines with 5 hex
digits per point, 3 for the current in 0.1 A and 2 for the drive (FF = 100% of `ramp_vmax`), the start included, then `ok pulse points`.

## Lowest frequency (from 4.10)

After a spark has hit ground, the arc loads the coil more and more and the frequency slides down. At some point there is
no frequency left that the bridge can follow. Then it switches in bursts, with spikes in the current. Measured on
2026-12-31 on the 10:341 ferrite coil: 486 kHz right after the strike, about 330 kHz when it went wrong, 14 mS later.

`min_freq` (x0.1 kHz, 0 = off, the default) ends the pulse when the frequency is below it for 0.3 mS. It works during
the ramp, not while the UD3 waits for a spark. A repeating run goes on with the next pulse.

- A long spark lowers the frequency too. `status` and the GUI show the lowest frequency of the last pulse: fire the
  longest spark you want, without a strike, and stay well below what it shows
- It is measured in whole PWM clocks, so in steps of 4 kHz around 350 kHz and 7 kHz around 480 kHz
- **4.10 read about 8% too high.** From 4.11 it agrees with a scope to about 1%, and `min_freq` means the real frequency.
  A `min_freq` that was set with 4.10 has to come down: 3750 becomes 3500, 3600 becomes 3400
- It has to be at least 0.55 x `start_freq`: the timer can't measure lower than half of `start_freq`. Check it again
  after changing `start_freq`
- Too high and every pulse ends 0.3 mS into the ramp. `status` then says so

## What stops a run

- ESC, `stop`, `disarm`
- Nothing received for 1 second (unplugged cable, crashed PC)
- With the GUI or phone app: 3 seconds of silence also disarms and turns the charger off. A plain terminal
  (`echo 1`) is allowed to be quiet, so there the charger stays on
- Gate drive undervoltage, battery or temperature fault
- The external trigger being released, when `ext_trig_enable` is 1
- The hardware watchdog

The hard primary current limit works as before. From 4.8 the pulsewidth and duty limits are counted by the 100 uS tick
instead of a PWM. That PWM only raised an interrupt, so it needed a working processor too. The hardware watchdog is still
what stops the bridge if the firmware hangs. A run that would hit the
pulsewidth or duty limiter is refused. If a pulse is cut short anyway (single pulses fired in quick
succession), it is counted in `status`.

## Going back to the control box

- Until the next reboot: `legacy`
- For good: `set comm_mode 2` then `save`, takes effect at the next boot
- Back to the console: the GUI offers this if the UD3 does not answer. Over the binary protocol it is
  `0x80|channel, 0x08, 'U', 'D', '3'`

Two things changed for the control box: the SLR bus voltage it sets lasts until reboot instead of being
stored in eeprom, and it is limited to 400 V.

DRSSTC mode is untouched in the binary protocol. The console has its settings but no commands to run it.

## For programs

- A command is answered with data lines, then one line starting with `ok` or `err`
- `T,...` lines are telemetry and `! ...` lines are events, they can arrive at any time.
  Fields: ms, bus V, battery V, battery cA, W, temp1, temp2, bus status, bus command, bus fault, UVLO ok,
  armed, running, pulses, limited, setpoint, and for the last pulse: point where the bus ran out (counted from 1,
  0 = it did not), bus at the start and at the end in 0.1 V, point where the soft current limit stepped in
  (0 = it did not), peak primary current in 0.1 A, points before the ramp began, how the start went (0 = no separate
  start, 1 = spark, 2 = no spark in time, 3 = lost sync), point where `min_freq` ended the pulse (0 = it did not), lowest
  frequency during the ramp in 0.1 kHz (0 = there was no ramp). New fields are added at the end
- A command may end in `*HH`, the CRC-8 (poly 0x07, init 0) of everything before the `*`. After `echo 0`
  the UD3 adds it to all its own lines
- `rl offset hex` loads ramp points, one byte (01 to FF) per 100 uS. `rc points crc` checks them (CRC-16
  CCITT, init FFFF) and makes them active. During a run the new ramp starts with the next pulse
- A single space on an empty line is ignored but counts as a sign of life

`UD3_GUI/ud3_link.py` does all of this and can be used from your own Python scripts.

## Bluetooth

Use a classic Bluetooth (SPP) module such as an HC-05. BLE-only modules (HM-10 and similar) do not make a COM
port in Windows and are not supported by the phone app. The module's serial settings have to match the UD3. In its
AT mode (usually 38400 8N1, lines ending in CR+LF, KEY/EN pin high while powering up):

```
AT+UART=115200,0,0
AT+NAME=UD3
AT+PSWD=...
```

`0,0` is 1 stop bit and no parity (`0,2` for even). An HC-06 only needs `AT+BAUD8`, sent without a line ending. Change the PIN from 1234: anyone in range who can pair can fire the coil.
Check the module's logic levels against your board: HC-05 RXD is a 3.3 V input.

Bluetooth can drop out next to a running coil. That is why silence stops everything, but it takes up to 1 second
for pulses and 3 for the charger. Keep a hardwired way to cut the power.

## Updating the firmware over serial

GUI: Firmware > Update UD3 firmware, and pick `CortexM3\ARM_GCC_541\Debug\UD3_4.cyacd`. Without the GUI:
`python ud3_flash.py COM5 UD3_4.cyacd`.

This needs the `UD3_Bootloader` project in the PSoC and a Bootloadable component named `Bootloadable_1` in this
schematic. Settings the two projects have to share: chip, System tab of the .cydwr, and the UART settings.

- If the bootloader project is ever changed or rebuilt, program UD3_4 with the programmer again
- An interrupted update can be started again, the bootloader keeps waiting
- Firmware that starts but has a broken console can only be replaced in the first 2 seconds after power-up, over
  a cable (Bluetooth reconnects too slowly), or with the programmer
