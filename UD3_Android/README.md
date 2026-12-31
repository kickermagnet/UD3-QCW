# UD3 phone app

**Not tested on a real phone or Bluetooth module yet**, only against a simulated UD3. Try it with the bus off first.

![Screens, from an earlier version](../docs/phone_app.png)

Install: copy `UD3.apk` to the phone, open it, and allow installing from that source when Android asks.
Needs Android 7 or newer and a classic Bluetooth module (HC-05), paired in Android's settings.

STOP, either volume key, or leaving the app (also a call or the screen going off) stops the pulses, disarms and
turns the charger off.

The app can't be connected at the same time as the PC: the module takes one connection.

`assets/index.html` is the interface and protocol, `MainActivity.java` the Bluetooth part. `build.sh` builds the APK.
`build.sh` makes `ud3.keystore` if there is none. It is a private key, so it is not in the repository. Android only
installs an update that is signed with the same key: to switch to your own build, uninstall the app first.
