# UD3 control on the PC

Start with `run_gui.bat`. The first run sets up its own Python environment and needs internet once.

## Ramps
From firmware 4.6 a ramp is a drive voltage. **100% =** (the `ramp_vmax` setting) says which bus voltage counts as full
scale. The UD3 makes up for the bus drooping or not being quite at its setpoint. If the ramp asks for more than the
bus has, a dashed line shows from where. Set it a bit under the bus voltage at the end of a pulse, which is shown
under the fire buttons. `CONSOLE.md` has the details.

From 4.7 **Hold current at** (the `soft_current` setting) is a second current limit below the hard one. Instead of
skipping cycles it trims the phase shift. The green line is the primary current that the UD3 measured in the last
pulse, the dotted one the drive it really gave. Every pulse that is shown is also saved in `pulses.jsonl` in the
session folder. In a fast run that is not every pulse.

From 4.8 a pulse can wait for a spark before the ramp begins (the `start_...` settings, see `CONSOLE.md`). That part of
the recording is drawn to the left of 0, and the text under the fire buttons says when the spark was seen.

## Bluetooth
Pair the module in Windows, then pick its **outgoing** COM port (Bluetooth settings > More Bluetooth options >
COM Ports). Windows usually makes two, the incoming one does not work. Module settings are in `CONSOLE.md`.
"NO SIGNAL FROM UD3" means no telemetry for a second. By then the UD3 is stopping by itself.

## Scope
The Scope panel is the one from RectMon and works the same way. It takes a DS4014 (or other DS4000) and a DS1074Z
(or other DS1000Z) over LAN and remembers each scope's address and channel names. If it can't connect, first
disconnect the scope in RectMon. `python rigol_scope.py IP` checks a scope without the GUI.

**Capture each shot on the scope** arms the scope, waits until it is ready, then fires. Set the trigger first, for
example on the primary current, with a level above the noise. If the scope doesn't arm or triggers early, the
coil doesn't fire.

## Ramp analysis
The **Ramp analysis** button opens a window that works out what happened during a pulse from a scope capture: drive,
current, frequency, top voltage, power, energy, spark length and resistance, and core flux, next to the ramp and the
recording of the UD3. It needs the whole ramp with drive voltage and primary current (Record: **Memory**, 20 MSa/s or
more if possible). While the window is open it shows each new capture. It also opens old ones, without the coil.

Only voltage, current and frequency are measured. The rest is calculated from the values under **Coil and channels**, so
choose the right coil first. The shaded bands show what a few percent error in those values does.

- **Spark length** is estimated from the spark's capacitance. Type in the length you measured, or put it in the label of
  the capture (81" strike), and the scale comes from that
- **Keep for comparison** leaves the curves as dotted lines behind the next capture
- **Export** saves `analysis.csv`, `analysis.json` and `analysis.png` in the folder of the capture
- Your coil values are saved in `coils.json`
- `python ramp_analysis.py FOLDER "COIL"` prints the numbers without the GUI

## Logs
`UD3_logs` in your user folder, one folder per connection: `telemetry.csv`, `shots.jsonl` (ramp, voltage, settings
and note of every shot) and `scope\HHMMSS_shot_001\` for each capture.
