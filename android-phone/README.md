# SURVIVE-X Android GNSS Companion Application

**Target Device:** Poco X7 Pro (Android 16, Xiaomi HyperOS)  
**Package:** `local.survivex.phone`  
**Purpose:** Streams genuine hardware satellite GNSS fixes ($GPGGA and u-blox $PUBX,00) over local Wi-Fi to the Arduino UNO Q navigation subsystem.

---

## 1. Prerequisites for Building

To build the APK on your host machine or Android Studio workstation:
1. **Java Development Kit (JDK):** JDK 17 or JDK 21 (Temurin or OpenJDK).
2. **Android SDK:**
   - Command-line Tools / SDK Platforms: Android 15/16 (API Level 35/36).
   - Build Tools: 35.0.0 or later.
3. **Gradle:** Gradle 8.9+ (or use Android Studio 2024.2+ / Ladybug).

---

## 2. Build Instructions

### Option A: Using Android Studio (Recommended)
1. Launch Android Studio.
2. Select **Open** and select the `android-phone/` directory.
3. Allow Gradle to synchronize dependencies.
4. Select build variant: **debug** or **release**.
5. Connect your Poco X7 Pro via USB (enable USB Debugging in Developer Options).
6. Click **Run** (`Shift + F10`) or navigate to **Build → Build Bundle(s) / APK(s) → Build APK(s)**.
7. The compiled APK will be generated at:
   `android-phone/build/outputs/apk/debug/android-phone-debug.apk`

### Option B: Command-Line Build (CLI)
If Gradle and Android SDK are installed in your PATH:
```bash
cd android-phone
./gradlew assembleDebug
```
To install directly to a connected phone over ADB:
```bash
adb install -r build/outputs/apk/debug/android-phone-debug.apk
```

---

## 3. Poco X7 Pro / HyperOS Battery Optimization Setup

Xiaomi HyperOS enforces aggressive background power management that can terminate network sockets when the screen is locked. To guarantee uninterrupted 1 Hz satellite streaming:

1. **Autostart Permission:**
   - Go to **Settings → Apps → Manage Apps → SURVIVE-X GNSS**.
   - Enable **Autostart**.
2. **Battery Saver Configuration:**
   - Under App Info, tap **Battery saver**.
   - Change from *Battery saver (recommended)* to **No restrictions**.
3. **Lock App in Memory (Recents Tray):**
   - Swipe up and hold to open the Recent Apps overview.
   - Long-press the **SURVIVE-X GNSS** app card.
   - Tap the **Padlock icon** (so the lock icon appears closed).
4. **Location Permissions:**
   - Tap **Permissions → Location**.
   - Select **Allow only while using the app** with **Use precise location** enabled. (The foreground notification maintains active service).

---

## 4. Operation Workflow with Arduino UNO Q

1. Turn on the **Personal Hotspot** on your Poco X7 Pro.
2. Ensure **Location / GPS** is turned ON in Android Quick Settings.
3. Power on the **Arduino UNO Q**. It will automatically connect to your hotspot.
4. Open **SURVIVE-X GNSS** on your phone and tap **START SHARING GNSS**.
5. The app begins broadcasting UDP beacons (port 8889) and listening for the UNO Q.
6. The UNO Q connects automatically, authenticates with token `SURVIVEX-GNSS-TOKEN-2026`, and live coordinates begin streaming to SURVIVE-X at 1 Hz.
7. If location is toggled off on the phone, the app sends `#STATUS GPS_DISABLED`, immediately triggering an outage on SURVIVE-X. When turned back on, SURVIVE-X reacquires after 3 progressing fixes.
