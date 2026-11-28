package local.survivex.phone;

import android.Manifest;
import android.app.Activity;
import android.app.AlertDialog;
import android.content.ComponentName;
import android.content.Context;
import android.content.Intent;
import android.content.ServiceConnection;
import android.content.pm.PackageManager;
import android.graphics.Color;
import android.graphics.Typeface;
import android.net.Uri;
import android.os.Build;
import android.os.Bundle;
import android.os.IBinder;
import android.provider.Settings;
import android.view.Gravity;
import android.widget.Button;
import android.widget.EditText;
import android.widget.LinearLayout;
import android.widget.ScrollView;
import android.widget.TextView;
import android.widget.Toast;

import java.util.Locale;

/**
 * Clean, lightweight, dependency-free UI for SURVIVE-X Wireless GNSS Bridge.
 * Controls foreground location streaming and displays live satellite telemetry.
 */
public class MainActivity extends Activity implements GnssBridgeService.StatusListener {

    private static final int PERMISSION_REQ_CODE = 42;

    private TextView statusHeader;
    private TextView connStatusView;
    private TextView satsView;
    private TextView coordsView;
    private TextView accuracyView;
    private TextView sentencesView;
    private EditText targetIpInput;
    private Button startStopButton;
    private Button hyperOsHelpButton;

    private GnssBridgeService bridgeService;
    private boolean isBound = false;
    private boolean isSharing = false;

    private final ServiceConnection serviceConnection = new ServiceConnection() {
        @Override
        public void onServiceConnected(ComponentName name, IBinder binder) {
            GnssBridgeService.LocalBinder localBinder = (GnssBridgeService.LocalBinder) binder;
            bridgeService = localBinder.getService();
            isBound = true;
            bridgeService.registerListener(MainActivity.this);
        }

        @Override
        public void onServiceDisconnected(ComponentName name) {
            bridgeService = null;
            isBound = false;
        }
    };

    @Override
    protected void onCreate(Bundle savedInstanceState) {
        super.onCreate(savedInstanceState);

        ScrollView scrollView = new ScrollView(this);
        scrollView.setBackgroundColor(0xFF101820); // Dark engineering theme

        LinearLayout root = new LinearLayout(this);
        root.setOrientation(LinearLayout.VERTICAL);
        root.setPadding(32, 48, 32, 48);

        TextView title = new TextView(this);
        title.setText("SURVIVE-X  ·  WIRELESS GNSS");
        title.setTextColor(0xFF2A9D8F); // Teal
        title.setTextSize(18);
        title.setTypeface(Typeface.DEFAULT_BOLD);
        title.setGravity(Gravity.CENTER_HORIZONTAL);
        root.addView(title);

        TextView subtitle = new TextView(this);
        subtitle.setText("Autonomous Satellite Bridge for Arduino UNO Q");
        subtitle.setTextColor(0xFF8393A0);
        subtitle.setTextSize(12);
        subtitle.setGravity(Gravity.CENTER_HORIZONTAL);
        subtitle.setPadding(0, 4, 0, 32);
        root.addView(subtitle);

        // Status Card
        LinearLayout card = new LinearLayout(this);
        card.setOrientation(LinearLayout.VERTICAL);
        card.setBackgroundColor(0xFF17212B);
        card.setPadding(24, 24, 24, 24);

        statusHeader = new TextView(this);
        statusHeader.setText("STREAMING: INACTIVE");
        statusHeader.setTextColor(0xFFE96A3A); // Burnt orange
        statusHeader.setTextSize(16);
        statusHeader.setTypeface(Typeface.DEFAULT_BOLD);
        card.addView(statusHeader);

        connStatusView = createFieldView("Link Status", "Disconnected");
        card.addView(connStatusView);

        satsView = createFieldView("Satellites (GPS_PROVIDER)", "0 in view / 0 in fix");
        card.addView(satsView);

        coordsView = createFieldView("Coordinates", "Awaiting satellite fix...");
        card.addView(coordsView);

        accuracyView = createFieldView("Accuracy & HDOP", "Unknown");
        card.addView(accuracyView);

        sentencesView = createFieldView("NMEA Sentences Streamed", "0 frames");
        card.addView(sentencesView);

        root.addView(card);

        // Target IP input (optional manual override)
        TextView ipLabel = new TextView(this);
        ipLabel.setText("UNO Q Host/IP (Blank = Auto-discovery):");
        ipLabel.setTextColor(0xFF8393A0);
        ipLabel.setTextSize(13);
        ipLabel.setPadding(0, 24, 0, 8);
        root.addView(ipLabel);

        targetIpInput = new EditText(this);
        targetIpInput.setHint("Auto-discovery (UDP 8889) or IP");
        targetIpInput.setHintTextColor(0xFF566473);
        targetIpInput.setTextColor(0xFFF5F2EB);
        targetIpInput.setBackgroundColor(0xFF17212B);
        targetIpInput.setPadding(16, 16, 16, 16);
        targetIpInput.setSingleLine(true);
        root.addView(targetIpInput);

        // Start / Stop Button
        startStopButton = new Button(this);
        startStopButton.setText("START SHARING GNSS");
        startStopButton.setBackgroundColor(0xFF2A9D8F);
        startStopButton.setTextColor(Color.WHITE);
        startStopButton.setTextSize(16);
        startStopButton.setTypeface(Typeface.DEFAULT_BOLD);
        startStopButton.setPadding(0, 24, 0, 24);
        LinearLayout.LayoutParams btnParams = new LinearLayout.LayoutParams(
                LinearLayout.LayoutParams.MATCH_PARENT, LinearLayout.LayoutParams.WRAP_CONTENT);
        btnParams.setMargins(0, 24, 0, 16);
        startStopButton.setLayoutParams(btnParams);
        startStopButton.setOnClickListener(v -> toggleSharing());
        root.addView(startStopButton);

        // HyperOS / Poco X7 Pro Battery Guide Button
        hyperOsHelpButton = new Button(this);
        hyperOsHelpButton.setText("POCO X7 PRO / HYPEROS SETUP GUIDE");
        hyperOsHelpButton.setBackgroundColor(0xFF23303D);
        hyperOsHelpButton.setTextColor(0xFFF5F2EB);
        hyperOsHelpButton.setTextSize(12);
        hyperOsHelpButton.setOnClickListener(v -> showHyperOsDialog());
        root.addView(hyperOsHelpButton);

        scrollView.addView(root);
        setContentView(scrollView);

        checkPermissions();
    }

    private TextView createFieldView(String title, String initialVal) {
        TextView tv = new TextView(this);
        tv.setText(String.format("%s: %s", title, initialVal));
        tv.setTextColor(0xFFF5F2EB);
        tv.setTextSize(13);
        tv.setPadding(0, 8, 0, 8);
        return tv;
    }

    private void checkPermissions() {
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.M) {
            String[] perms;
            if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU) {
                perms = new String[]{
                        Manifest.permission.ACCESS_FINE_LOCATION,
                        Manifest.permission.ACCESS_COARSE_LOCATION,
                        Manifest.permission.POST_NOTIFICATIONS
                };
            } else {
                perms = new String[]{
                        Manifest.permission.ACCESS_FINE_LOCATION,
                        Manifest.permission.ACCESS_COARSE_LOCATION
                };
            }

            boolean allGranted = true;
            for (String p : perms) {
                if (checkSelfPermission(p) != PackageManager.PERMISSION_GRANTED) {
                    allGranted = false;
                    break;
                }
            }
            if (!allGranted) {
                requestPermissions(perms, PERMISSION_REQ_CODE);
            }
        }
    }

    private void toggleSharing() {
        if (!isSharing) {
            Intent intent = new Intent(this, GnssBridgeService.class);
            intent.setAction(GnssBridgeService.ACTION_START);
            String target = targetIpInput.getText().toString().trim();
            if (!target.isEmpty()) {
                intent.putExtra(GnssBridgeService.EXTRA_TARGET, target);
            }
            if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
                startForegroundService(intent);
            } else {
                startService(intent);
            }
            bindService(intent, serviceConnection, Context.BIND_AUTO_CREATE);
            isSharing = true;
            startStopButton.setText("STOP SHARING GNSS");
            startStopButton.setBackgroundColor(0xFFE96A3A);
            statusHeader.setText("STREAMING: ACTIVE (1 Hz)");
            statusHeader.setTextColor(0xFF2A9D8F);
        } else {
            if (isBound) {
                unbindService(serviceConnection);
                isBound = false;
            }
            Intent intent = new Intent(this, GnssBridgeService.class);
            intent.setAction(GnssBridgeService.ACTION_STOP);
            startService(intent);
            isSharing = false;
            startStopButton.setText("START SHARING GNSS");
            startStopButton.setBackgroundColor(0xFF2A9D8F);
            statusHeader.setText("STREAMING: INACTIVE");
            statusHeader.setTextColor(0xFFE96A3A);
            connStatusView.setText("Link Status: Disconnected");
        }
    }

    @Override
    public void onStatusUpdated(GnssBridgeService.ServiceSnapshot snap) {
        if (snap.running) {
            statusHeader.setText(snap.locationEnabled ? "STREAMING: ACTIVE (1 Hz)" : "WARNING: GPS DISABLED IN SETTINGS");
            statusHeader.setTextColor(snap.locationEnabled ? 0xFF2A9D8F : 0xFFE96A3A);
        }
        connStatusView.setText(String.format("Link Status: %s", snap.connectionState));
        satsView.setText(String.format(Locale.US, "Satellites (GPS_PROVIDER): %d in view / %d used in fix",
                snap.satsInView, snap.satsUsed));

        if (snap.location != null) {
            coordsView.setText(String.format(Locale.US, "Coordinates: %.5f°, %.5f° (Alt: %.1f m)",
                    snap.location.getLatitude(), snap.location.getLongitude(),
                    snap.location.hasAltitude() ? snap.location.getAltitude() : 0.0));
            accuracyView.setText(String.format(Locale.US, "Accuracy: ±%.1f m | HDOP: %.1f",
                    snap.location.getAccuracy(), snap.hdop));
        } else {
            coordsView.setText("Coordinates: Awaiting satellite fix...");
        }

        sentencesView.setText(String.format(Locale.US, "NMEA Sentences Streamed: %d frames", snap.sentences));
    }

    private void showHyperOsDialog() {
        AlertDialog.Builder builder = new AlertDialog.Builder(this);
        builder.setTitle("HyperOS / Poco X7 Pro Optimization");
        builder.setMessage(
                "Xiaomi HyperOS aggressively kills background location services when the screen locks.\n\n" +
                "To guarantee continuous 1 Hz GNSS streaming:\n\n" +
                "1. Autostart: Enable in App Info.\n" +
                "2. Battery Saver: Set to 'No restrictions' (crucial).\n" +
                "3. Lock in Recents: Open Recent Apps overview, long-press SURVIVE-X card, tap Padlock.\n" +
                "4. Hotspot: Enable Wi-Fi Hotspot on phone for Arduino UNO Q."
        );
        builder.setPositiveButton("Open App Settings", (dialog, which) -> {
            Intent intent = new Intent(Settings.ACTION_APPLICATION_DETAILS_SETTINGS);
            intent.setData(Uri.fromParts("package", getPackageName(), null));
            startActivity(intent);
        });
        builder.setNegativeButton("OK", null);
        builder.show();
    }

    @Override
    protected void onStart() {
        super.onStart();
        Intent intent = new Intent(this, GnssBridgeService.class);
        bindService(intent, serviceConnection, Context.BIND_AUTO_CREATE);
    }

    @Override
    protected void onStop() {
        super.onStop();
        if (isBound) {
            if (bridgeService != null) {
                bridgeService.unregisterListener(this);
            }
            unbindService(serviceConnection);
            isBound = false;
        }
    }
}
