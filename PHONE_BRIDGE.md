# Local phone sensors for the Mac simulator

This opt-in developer input runs on the Mac simulator. The GPS label identifies the phone as the position source. Android Chrome can supply a fused location. The native client explicitly selects Android's GPS provider. Both retain the reported horizontal accuracy. The normal launch still uses the existing GNSS reader.

## Pair on private Wi-Fi

1. Connect the Mac and Android to the same trusted Wi-Fi. Client isolation must be off. Use a private LAN without port forwarding, public proxies, tunnels or VPN exposure. Enable automatic time on both devices. For fully offline testing, disconnect the LAN's upstream internet and disable mobile data. The sharing clients use only the specified Mac endpoint. Android's own location provider settings determine whether the OS uses network-assisted location.
2. Identify the Mac's Wi-Fi address and actual subnet prefix. On a typical Mac, use `networksetup -listallhardwareports`, then `ifconfig en0` for the interface listed as Wi-Fi. For example, mask `0xffffff00` means `/24`. Use that address for both the certificate IP SAN and the listener.
3. Supply a LAN server certificate trusted by the phone. For a disposable lab, use OpenSSL 3 in a fresh private directory. Replace the example address.

```sh
umask 077
lab=$(mktemp -d)
ip=192.168.1.23
openssl req -x509 -newkey rsa:2048 -nodes -days 1 -subj '/CN=SURVIVE-X local test CA' -keyout "$lab/root.key" -out "$lab/phone-ca.crt" -addext 'basicConstraints=critical,CA:TRUE,pathlen:0' -addext 'keyUsage=critical,keyCertSign'
openssl req -new -newkey rsa:2048 -nodes -subj "/CN=$ip" -keyout "$lab/server.key" -out "$lab/server.csr"
printf 'basicConstraints=CA:FALSE\nsubjectAltName=IP:%s\nextendedKeyUsage=serverAuth\n' "$ip" > "$lab/extensions"
openssl x509 -req -in "$lab/server.csr" -CA "$lab/phone-ca.crt" -CAkey "$lab/root.key" -CAcreateserial -days 1 -extfile "$lab/extensions" -out "$lab/server.crt"
.venv/bin/python app.py --phone-lan "$ip/24" --phone-cert "$lab/server.crt" --phone-key "$lab/server.key" --waypoints "$lab/wp.json"
```

4. Transfer **only the public CA certificate** to the phone over a trusted local transfer. Install it using Android Settings → Install a CA certificate (names vary). A user CA affects other apps that trust user CAs. Remove this test CA when finished and keep the signing key private. Managed phones may disallow this installation.
5. Open the **complete private pairing URL** printed by the Mac in Android Chrome. Its fragment contains a bearer secret. Keep it off shared messaging and screenshots. Use a trusted HTTPS connection without certificate warnings. Tap **Start sharing**, grant precise location and leave the tab visible. Open **Maps** on the Mac. GPS sharing works independently of the optional compass test. Stop, tab hiding and locking stop browser sharing. Reopen the full pairing URL after a page reload.
6. A new Start replaces the previous session. Restarting the simulator rotates the pairing secret. Stop invalidates the session immediately when delivered. A lost connection expires observations after four seconds without an accepted packet.

## Experimental Chrome compass (Stage 13.8)

With sharing active, tap **Start compass test** and grant motion/orientation access if prompted. Keep Chrome visible and the handset face up within 35° of flat. Point the **top edge of the displayed page** forward. Turn the phone one quarter turn at a time. Check the raw axes, screen angle, derived heading, sample age and Mac acknowledgement. With Maps open, check that **PHONE COMPASS — EXPERIMENTAL** appears and that the north needle rotates opposite the handset. Try portrait and landscape. Lock the phone or press Stop and confirm the needle disappears. GPS can continue if compass permission is denied.

The page listens for both orientation event names. A finite alpha alone gives no north reference. The W3C path requires the event’s absolute flag plus usable alpha, beta, gamma and screen orientation. The browser may expose an API without delivering any readings. Relative-only events remain visible in diagnostics. The portrait WebKit fallback reads its compass heading directly. Chrome typically supplies no heading accuracy estimate. The preview uses the browser’s reported north without applying a magnetic correction or certifying true north. It cannot supply destination steering or a recorded navigation heading. A preview expires after three seconds without a fresh orientation measurement. [W3C orientation frames and rotation conventions](https://www.w3.org/TR/orientation-event/)

## Native compass option

Open the `android-phone` project with Android Studio, select JDK 17, Android SDK 35 and Gradle 8.9 for Android Gradle Plugin 8.7.3. Build the debug variant and run it on an Android 8+ phone. With those build tools installed, `gradle -p android-phone assembleDebug` builds the APK. Android build dependencies may need a first-time development-machine download. The installed app works offline.

Restart the Mac command with `--phone-declination DEGREES` using a **verified current east-positive declination for the test location**. Paste the new URL into SURVIVE-X Phone, tap Start, grant precise location, then tap Start again if prompted. Hold the phone face-up in portrait, pointing its **top edge** along the direction being tested. Leave the app in the foreground.

The sender uses TYPE_ROTATION_VECTOR, whose Android world frame references geomagnetic north. It requires high sensor status, a reported heading-error estimate of at most 15°, and pitch/roll within about 30° of flat. These are developer acceptance gates, not independently measured accuracy guarantees. It discards mock-provider locations. Relative/game rotation vectors and GPS course are never substituted. Mac navigation applies the supplied declination once. Missing heading accuracy metadata, calibration, a suitable sensor or verified declination leaves steering unavailable. [Android position sensors](https://developer.android.com/develop/sensors-and-location/sensors/sensors_position)

## Field acceptance

- **Indoor rotation.** Select a destination and obtain a fresh position within the existing 30 m accuracy limit (a window or outdoor position may be required). Rotate the native phone through quarter turns and across north. Confirm the arrow changes while distance stays roughly steady. Move near magnetic interference, tilt the handset or lock it. Check for loss of guidance. A device that continues reporting high accuracy near interference still needs independent comparison against a known heading.
- **Outdoor walk.** Find a safe open area, select a destination and walk at least 60 m. Check changes in PHONE GPS coordinates and distance. A stale sample (>10 s), missing fix or accuracy worse than 30 m suppresses steering. Browser GPS with a usable fix still shows distance and absolute bearing independently of the optional experimental needle. The Mac must not display the phone location as NEO-6M data.
- **Disconnect.** Tap Stop, then repeat with Wi-Fi switched off. Verify loss of live guidance. Old packets cannot revive a stopped session. For reconnect, turn Wi-Fi on and start sharing again.
- **Recording.** In the temporary workspace, use Journey → Start recording and confirm if you want to record real locations. Select a destination, move, disconnect and stop the journey. Use `.venv/bin/python journey.py list "$lab/survivex-journeys.sqlite"` and `.venv/bin/python journey.py export "$lab/survivex-journeys.sqlite" SESSION_ID "$lab/phone.json"`. Open rescue.html offline and import the export. Select PHONE GPS. Session IDs and filenames belong to your local evidence. AI text still requires separate consent.

If pairing fails, check peer isolation, correct interface prefix, Mac firewall access for Python, certificate expiry/IP SAN and Android certificate trust. Use the private LAN only. Browser geolocation requires a secure context and user permission. [Geolocation watchPosition](https://developer.mozilla.org/en-US/docs/Web/API/Geolocation/watchPosition)
