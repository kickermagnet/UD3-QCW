#!/bin/bash
# Builds UD3.apk without Android Studio. On Debian/Ubuntu:
#   apt install aapt zipalign apksigner dalvik-exchange libandroid-23-java default-jdk
# Keep ud3.keystore: Android only accepts an update that is signed with the same key.
set -e
cd "$(dirname "$0")"
JAR=/usr/lib/android-sdk/platforms/android-23/android.jar
rm -rf build && mkdir -p build/classes
[ -f ud3.keystore ] || keytool -genkeypair -keystore ud3.keystore -alias ud3 -storepass ud3coil -keypass ud3coil \
    -keyalg RSA -keysize 2048 -validity 20000 -dname "CN=UD3"
javac -nowarn -source 8 -target 8 -bootclasspath $JAR -d build/classes $(find src -name '*.java')
dalvik-exchange --dex --output=build/classes.dex build/classes
aapt package -f -M AndroidManifest.xml -S res -A assets -I $JAR -F build/u.apk
(cd build && aapt add u.apk classes.dex)
zipalign -f 4 build/u.apk build/a.apk
apksigner sign --ks ud3.keystore --ks-pass pass:ud3coil --key-pass pass:ud3coil --out UD3.apk build/a.apk
apksigner verify --verbose UD3.apk
