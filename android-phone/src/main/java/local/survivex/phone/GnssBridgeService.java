package local.survivex.phone;

import android.app.Notification;
import android.app.NotificationChannel;
import android.app.NotificationManager;
import android.app.PendingIntent;
import android.app.Service;
import android.content.BroadcastReceiver;
import android.content.Context;
import android.content.Intent;
import android.content.IntentFilter;
import android.location.GnssStatus;
import android.location.Location;
import android.location.LocationListener;
import android.location.LocationManager;
import android.location.OnNmeaMessageListener;
import android.net.wifi.WifiManager;
import android.os.Binder;
import android.os.Build;
import android.os.Bundle;
import android.os.Handler;
import android.os.IBinder;
import android.os.Looper;
import android.os.PowerManager;
import android.util.Log;

import org.json.JSONObject;

import java.io.BufferedReader;
import java.io.InputStreamReader;
import java.io.OutputStream;
import java.net.DatagramPacket;
import java.net.DatagramSocket;
import java.net.InetAddress;
import java.net.ServerSocket;
import java.net.Socket;
import java.nio.charset.StandardCharsets;
import java.util.concurrent.CopyOnWriteArrayList;
import java.util.concurrent.ArrayBlockingQueue;
import java.util.concurrent.ThreadPoolExecutor;
import java.util.concurrent.TimeUnit;
import android.os.SystemClock;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;

/**
 * Android Foreground Service streaming genuine satellite GNSS fixes over Wi-Fi
 * to the Arduino UNO Q SURVIVE-X receiver.
 *
 * Fully supports Android 16 (API 36) / Android 14+ foreground service types.
 */
public class GnssBridgeService extends Service implements LocationListener {

    private static final String TAG = "SurviveX.GNSS";
    public static final String CHANNEL_ID = "survivex_gnss_channel";
    public static final int NOTIFICATION_ID = 1001;

    public static final String ACTION_START = "local.survivex.phone.START";
    public static final String ACTION_STOP = "local.survivex.phone.STOP";
    public static final String EXTRA_TOKEN = "token";
    public static final String EXTRA_PORT = "port";
    public static final String EXTRA_TARGET = "target";

    private final IBinder binder = new LocalBinder();
    private final ExecutorService networkPool = Executors.newCachedThreadPool();
    private final ThreadPoolExecutor writer = new ThreadPoolExecutor(
            1, 1, 0, TimeUnit.SECONDS, new ArrayBlockingQueue<>(32),
            new ThreadPoolExecutor.DiscardOldestPolicy());
    private final Handler mainHandler = new Handler(Looper.getMainLooper());

    private LocationManager locationManager;
    private PowerManager.WakeLock wakeLock;
    private WifiManager.MulticastLock multicastLock;

    private String authToken = "SURVIVEX-GNSS-TOKEN-2026";
    private int tcpPort = 8888;
    private String explicitTarget = null;

    private volatile boolean isRunning = false;
    private volatile boolean isLocationEnabled = true;
    private volatile int satellitesInView = 0;
    private volatile int satellitesUsed = 0;
    private volatile double currentHdop = 1.0;
    private volatile long sentencesSent = 0;
    private volatile String connectionState = "DISCONNECTED";
    private volatile Location lastKnownLocation = null;

    private ServerSocket serverSocket;
    private final CopyOnWriteArrayList<Socket> activeClients = new CopyOnWriteArrayList<>();
    private Socket outboundClientSocket;

    public interface StatusListener {
        void onStatusUpdated(ServiceSnapshot snapshot);
    }

    private final CopyOnWriteArrayList<StatusListener> statusListeners = new CopyOnWriteArrayList<>();

    public static class ServiceSnapshot {
        public boolean running;
        public boolean locationEnabled;
        public int satsInView;
        public int satsUsed;
        public double hdop;
        public long sentences;
        public String connectionState;
        public Location location;
    }

    public class LocalBinder extends Binder {
        public GnssBridgeService getService() {
            return GnssBridgeService.this;
        }
    }

    private final BroadcastReceiver providerChangeReceiver = new BroadcastReceiver() {
        @Override
        public void onReceive(Context context, Intent intent) {
            if (LocationManager.PROVIDERS_CHANGED_ACTION.equals(intent.getAction())) {
                checkLocationProviderState();
            }
        }
    };

    private final GnssStatus.Callback gnssStatusCallback = new GnssStatus.Callback() {
        @Override
        public void onSatelliteStatusChanged(GnssStatus status) {
            int inView = status.getSatelliteCount();
            int used = 0;
            for (int i = 0; i < inView; i++) {
                if (status.usedInFix(i)) {
                    used++;
                }
            }
            satellitesInView = inView;
            satellitesUsed = used;
            notifySnapshot();
        }
    };

    private final OnNmeaMessageListener nmeaListener = (message, timestamp) -> {
        if (!isRunning || !isLocationEnabled) return;
        String line = message.trim();
        if (line.startsWith("$GPGGA") || line.startsWith("$GNGGA") || line.startsWith("$PUBX")) {
            broadcastNmeaLine(line);
        }
    };

    @Override
    public void onCreate() {
        super.onCreate();
        locationManager = (LocationManager) getSystemService(Context.LOCATION_SERVICE);
        createNotificationChannel();

        PowerManager pm = (PowerManager) getSystemService(Context.POWER_SERVICE);
        if (pm != null) {
            wakeLock = pm.newWakeLock(PowerManager.PARTIAL_WAKE_LOCK, "survivex:gnss_lock");
        }

        WifiManager wm = (WifiManager) getApplicationContext().getSystemService(Context.WIFI_SERVICE);
        if (wm != null) {
            multicastLock = wm.createMulticastLock("survivex:multicast");
        }

        registerReceiver(providerChangeReceiver, new IntentFilter(LocationManager.PROVIDERS_CHANGED_ACTION));
    }

    @Override
    public int onStartCommand(Intent intent, int flags, int startId) {
        if (intent != null) {
            String action = intent.getAction();
            if (ACTION_START.equals(action)) {
                authToken = intent.getStringExtra(EXTRA_TOKEN) != null ? intent.getStringExtra(EXTRA_TOKEN) : authToken;
                tcpPort = intent.getIntExtra(EXTRA_PORT, tcpPort);
                explicitTarget = intent.getStringExtra(EXTRA_TARGET);
                startStreaming();
            } else if (ACTION_STOP.equals(action)) {
                stopStreaming();
                stopSelf();
            }
        }
        return START_STICKY;
    }

    private void createNotificationChannel() {
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
            NotificationChannel channel = new NotificationChannel(
                    CHANNEL_ID,
                    "SURVIVE-X GNSS Streaming",
                    NotificationManager.IMPORTANCE_LOW
            );
            channel.setDescription("Streams satellite location to Arduino UNO Q");
            NotificationManager nm = getSystemService(NotificationManager.class);
            if (nm != null) {
                nm.createNotificationChannel(channel);
            }
        }
    }

    private Notification buildNotification(String statusText) {
        Intent notificationIntent = new Intent(this, MainActivity.class);
        PendingIntent pendingIntent = PendingIntent.getActivity(
                this, 0, notificationIntent,
                PendingIntent.FLAG_IMMUTABLE | PendingIntent.FLAG_UPDATE_CURRENT
        );

        Notification.Builder builder;
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
            builder = new Notification.Builder(this, CHANNEL_ID);
        } else {
            builder = new Notification.Builder(this);
        }

        return builder.setContentTitle("SURVIVE-X GNSS Active")
                .setContentText(statusText)
                .setSmallIcon(android.R.drawable.ic_menu_mylocation)
                .setContentIntent(pendingIntent)
                .setOngoing(true)
                .build();
    }

    private void updateNotification(String text) {
        NotificationManager nm = (NotificationManager) getSystemService(Context.NOTIFICATION_SERVICE);
        if (nm != null && isRunning) {
            nm.notify(NOTIFICATION_ID, buildNotification(text));
        }
    }

    private void startStreaming() {
        if (isRunning) return;
        isRunning = true;

        if (wakeLock != null && !wakeLock.isHeld()) {
            wakeLock.acquire(12 * 60 * 60 * 1000L); // 12 hours max
        }
        if (multicastLock != null && !multicastLock.isHeld()) {
            multicastLock.acquire();
        }

        startForeground(NOTIFICATION_ID, buildNotification("Initializing GNSS satellite listener..."));

        checkLocationProviderState();

        try {
            locationManager.requestLocationUpdates(
                    LocationManager.GPS_PROVIDER,
                    1000L, 0.0f, this, Looper.getMainLooper()
            );
            locationManager.registerGnssStatusCallback(gnssStatusCallback, mainHandler);
            locationManager.addNmeaListener(nmeaListener, mainHandler);
        } catch (SecurityException se) {
            Log.e(TAG, "Location permission missing", se);
            stopStreaming();
            return;
        }

        Log.i(TAG, "Starting GNSS bridge");
        networkPool.execute(() -> {
            while (isRunning) {
                broadcastControlMessage("#STATUS HEARTBEAT\n");
                try { Thread.sleep(2000); }
                catch (InterruptedException exc) { Thread.currentThread().interrupt(); break; }
            }
        });

        // Start Network Threads
        startTcpServer();
        startUdpBeacon();
        if (explicitTarget != null) {
            startOutboundConnection(explicitTarget);
        }

        updateNotification("Awaiting satellite lock...");
        notifySnapshot();
    }

    private void stopStreaming() {
        if (!isRunning) return;
        isRunning = false;

        broadcastControlMessage("#STATUS GPS_DISABLED\n");

        try {
            locationManager.removeUpdates(this);
            locationManager.unregisterGnssStatusCallback(gnssStatusCallback);
            locationManager.removeNmeaListener(nmeaListener);
        } catch (SecurityException ignored) {}

        closeAllSockets();

        if (wakeLock != null && wakeLock.isHeld()) {
            wakeLock.release();
        }
        if (multicastLock != null && multicastLock.isHeld()) {
            multicastLock.release();
        }

        stopForeground(true);
        connectionState = "DISCONNECTED";
        notifySnapshot();
    }

    private void checkLocationProviderState() {
        boolean enabled = locationManager != null && locationManager.isProviderEnabled(LocationManager.GPS_PROVIDER);
        if (isLocationEnabled != enabled) {
            isLocationEnabled = enabled;
            if (!enabled) {
                updateNotification("Location Services DISABLED on Phone");
                broadcastControlMessage("#STATUS GPS_DISABLED\n");
            } else {
                updateNotification("Location Services RESTORED");
                broadcastControlMessage("#STATUS GPS_ENABLED\n");
            }
            notifySnapshot();
        }
    }

    @Override
    public void onLocationChanged(Location loc) {
        if (!isRunning || !isLocationEnabled) return;
        if (loc.isFromMockProvider()) return; // Strictly hardware satellites only

        lastKnownLocation = loc;
        if (loc.hasAccuracy()) {
            currentHdop = Math.max(0.6, Math.min(4.0, loc.getAccuracy() / 4.0));
        }

        // Broadcast genuine NMEA sentences with exact satellite and accuracy metrics
        String gga = NmeaBuilder.buildGga(loc, satellitesUsed, currentHdop);
        String pubx = NmeaBuilder.buildPubx00(loc, satellitesUsed);

        broadcastNmeaLine(gga);
        broadcastNmeaLine(pubx);

        String statusStr = String.format("1 Hz | %d Sats | Acc: ±%.1fm", satellitesUsed, loc.getAccuracy());
        updateNotification(statusStr);
        notifySnapshot();
    }

    @Override
    public void onProviderEnabled(String provider) {
        if (LocationManager.GPS_PROVIDER.equals(provider)) {
            checkLocationProviderState();
        }
    }

    @Override
    public void onProviderDisabled(String provider) {
        if (LocationManager.GPS_PROVIDER.equals(provider)) {
            checkLocationProviderState();
        }
    }

    @Override public void onStatusChanged(String provider, int status, Bundle extras) {}

    private void startTcpServer() {
        networkPool.execute(() -> {
            try {
                serverSocket = new ServerSocket(tcpPort);
                Log.i(TAG, "TCP Server listening on port " + tcpPort);
                while (isRunning) {
                    Socket client = serverSocket.accept();
                    networkPool.execute(() -> handleClientSocket(client));
                }
            } catch (Exception exc) {
                if (isRunning) Log.w(TAG, "Server socket closed: " + exc.getMessage());
            }
        });
    }

    private void handleClientSocket(Socket socket) {
        try {
            socket.setTcpNoDelay(true);
            socket.setSoTimeout(5000);
            BufferedReader reader = new BufferedReader(new InputStreamReader(socket.getInputStream(), StandardCharsets.UTF_8));
            OutputStream writer = socket.getOutputStream();

            // Read AUTH line
            String authLine = reader.readLine();
            if (authLine == null || !authLine.trim().equals("AUTH " + authToken)) {
                writer.write("ERROR Unauthorized\n".getBytes(StandardCharsets.UTF_8));
                writer.flush();
                socket.close();
                return;
            }

            writer.write("OK SURVIVEX_AUTHENTICATED\n".getBytes(StandardCharsets.UTF_8));
            writer.flush();

            activeClients.add(socket);
            connectionState = "CONNECTED (" + socket.getInetAddress().getHostAddress() + ")";
            notifySnapshot();

            // Keep connection alive and monitor disconnects
            while (isRunning && !socket.isClosed()) {
                Thread.sleep(1000);
            }
        } catch (Exception exc) {
            Log.d(TAG, "Client socket handler finished: " + exc.getMessage());
        } finally {
            activeClients.remove(socket);
            try { socket.close(); } catch (Exception ignored) {}
            if (activeClients.isEmpty() && outboundClientSocket == null) {
                connectionState = "DISCONNECTED";
            }
            notifySnapshot();
        }
    }

    private void startOutboundConnection(String host) {
        networkPool.execute(() -> {
            while (isRunning) {
                try {
                    Socket sock = new Socket(host, tcpPort);
                    sock.setTcpNoDelay(true);
                    OutputStream out = sock.getOutputStream();
                    out.write(("AUTH " + authToken + "\n").getBytes(StandardCharsets.UTF_8));
                    out.flush();

                    BufferedReader in = new BufferedReader(new InputStreamReader(sock.getInputStream(), StandardCharsets.UTF_8));
                    String resp = in.readLine();
                    if ("OK SURVIVEX_GNSS_READY".equals(resp)) {
                        outboundClientSocket = sock;
                        connectionState = "CONNECTED TO UNO Q (" + host + ")";
                        notifySnapshot();
                        while (isRunning && !sock.isClosed()) {
                            Thread.sleep(1000);
                        }
                    }
                } catch (Exception exc) {
                    Log.w(TAG, "Outbound connection failed", exc);
                } finally {
                    if (outboundClientSocket != null) {
                        try { outboundClientSocket.close(); } catch (Exception ignored) {}
                        outboundClientSocket = null;
                    }
                }
                try { Thread.sleep(2000); } catch (InterruptedException ignored) {}
            }
        });
    }

    private void startUdpBeacon() {
        networkPool.execute(() -> {
            DatagramSocket udp = null;
            try {
                udp = new DatagramSocket();
                udp.setBroadcast(true);
                while (isRunning) {
                    try {
                        JSONObject beacon = new JSONObject();
                        beacon.put("service", "SURVIVEX_GNSS");
                        beacon.put("version", 1);
                        beacon.put("port", tcpPort);
                        beacon.put("sats", satellitesUsed);
                        beacon.put("status", isLocationEnabled ? "ACTIVE" : "GPS_DISABLED");

                        byte[] data = beacon.toString().getBytes(StandardCharsets.UTF_8);

                        // Broadcast to universal broadcast address
                        try {
                            udp.send(new DatagramPacket(data, data.length, InetAddress.getByName("255.255.255.255"), 8889));
                        } catch (Exception ignored) {}

                        // Dynamically discover all active network interfaces and broadcast on their directed subnets
                        java.util.Enumeration<java.net.NetworkInterface> interfaces = java.net.NetworkInterface.getNetworkInterfaces();
                        if (interfaces != null) {
                            while (interfaces.hasMoreElements()) {
                                java.net.NetworkInterface ni = interfaces.nextElement();
                                if (!ni.isUp() || ni.isLoopback()) continue;
                                for (java.net.InterfaceAddress ifAddr : ni.getInterfaceAddresses()) {
                                    java.net.InetAddress broadcast = ifAddr.getBroadcast();
                                    if (broadcast != null) {
                                        beacon.put("ip", ifAddr.getAddress().getHostAddress());
                                        byte[] ifData = beacon.toString().getBytes(StandardCharsets.UTF_8);
                                        udp.send(new DatagramPacket(ifData, ifData.length, broadcast, 8889));
                                    }
                                }
                            }
                        }
                    } catch (Exception exc) {
                        Log.d(TAG, "Beacon error: " + exc.getMessage());
                    }
                    Thread.sleep(2000);
                }
            } catch (Exception exc) {
                Log.w(TAG, "UDP Beacon socket error: " + exc.getMessage());
            } finally {
                if (udp != null) udp.close();
            }
        });
    }

    private void broadcastNmeaLine(String nmea) {
        final String message = nmea;
        final long created = SystemClock.elapsedRealtime();
        writer.execute(() -> {
            if (isRunning && SystemClock.elapsedRealtime() - created <= 2000)
                writeNmeaLine(message);
        });
    }

    private synchronized void writeNmeaLine(String nmea) {
        if (!nmea.endsWith("\r\n")) {
            nmea = nmea + "\r\n";
        }
        byte[] payload = nmea.getBytes(StandardCharsets.US_ASCII);
        sentencesSent++;

        for (Socket s : activeClients) {
            try {
                OutputStream out = s.getOutputStream();
                out.write(payload);
                out.flush();
            } catch (Exception exc) {
                Log.w(TAG, "GNSS transmission failed", exc);
                activeClients.remove(s);
                try { s.close(); } catch (Exception ignored) {}
            }
        }

        if (outboundClientSocket != null) {
            try {
                OutputStream out = outboundClientSocket.getOutputStream();
                out.write(payload);
                out.flush();
            } catch (Exception exc) {
                Log.w(TAG, "Outbound GNSS transmission failed", exc);
                try { outboundClientSocket.close(); } catch (Exception ignored) {}
                outboundClientSocket = null;
            }
        }
    }

    private void broadcastControlMessage(String msg) {
        writer.execute(() -> writeControlMessage(msg));
    }

    private synchronized void writeControlMessage(String msg) {
        byte[] payload = msg.getBytes(StandardCharsets.UTF_8);
        for (Socket s : activeClients) {
            try {
                s.getOutputStream().write(payload);
                s.getOutputStream().flush();
            } catch (Exception exc) { Log.w(TAG, "Control transmission failed", exc); }
        }
        if (outboundClientSocket != null) {
            try {
                outboundClientSocket.getOutputStream().write(payload);
                outboundClientSocket.getOutputStream().flush();
            } catch (Exception ignored) {}
        }
    }

    private void closeAllSockets() {
        if (serverSocket != null) {
            try { serverSocket.close(); } catch (Exception ignored) {}
            serverSocket = null;
        }
        for (Socket s : activeClients) {
            try { s.close(); } catch (Exception ignored) {}
        }
        activeClients.clear();
        if (outboundClientSocket != null) {
            try { outboundClientSocket.close(); } catch (Exception ignored) {}
            outboundClientSocket = null;
        }
    }

    public void registerListener(StatusListener listener) {
        statusListeners.add(listener);
        notifySnapshot();
    }

    public void unregisterListener(StatusListener listener) {
        statusListeners.remove(listener);
    }

    private void notifySnapshot() {
        ServiceSnapshot snap = new ServiceSnapshot();
        snap.running = isRunning;
        snap.locationEnabled = isLocationEnabled;
        snap.satsInView = satellitesInView;
        snap.satsUsed = satellitesUsed;
        snap.hdop = currentHdop;
        snap.sentences = sentencesSent;
        snap.connectionState = connectionState;
        snap.location = lastKnownLocation;

        mainHandler.post(() -> {
            for (StatusListener l : statusListeners) {
                l.onStatusUpdated(snap);
            }
        });
    }

    @Override
    public IBinder onBind(Intent intent) {
        return binder;
    }

    @Override
    public void onDestroy() {
        stopStreaming();
        writer.shutdownNow();
        unregisterReceiver(providerChangeReceiver);
        super.onDestroy();
    }
}
