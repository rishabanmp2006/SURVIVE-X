package local.survivex.phone;

import android.Manifest;
import android.app.Activity;
import android.content.pm.PackageManager;
import android.hardware.*;
import android.location.*;
import android.os.*;
import android.widget.*;
import java.net.*;
import java.io.*;
import java.nio.charset.StandardCharsets;
import java.util.concurrent.*;
import javax.net.ssl.HttpsURLConnection;
import org.json.JSONObject;

/** Foreground-only GPS provider and magnetic-north rotation vector, portrait top-edge heading. */
public class ShareActivity extends Activity implements SensorEventListener, LocationListener {
    private final ScheduledExecutorService io = Executors.newSingleThreadScheduledExecutor();
    private final Handler main = new Handler(Looper.getMainLooper());
    private SensorManager sensors;
    private LocationManager locations;
    private EditText url;
    private TextView status;
    private JSONObject pos, heading;
    private int generation;
    private boolean sharing;
    private long seq;
    private String base, token, session;

    @Override public void onCreate(Bundle b) {
        super.onCreate(b);
        sensors = getSystemService(SensorManager.class);
        locations = getSystemService(LocationManager.class);
        LinearLayout layout = new LinearLayout(this);
        layout.setOrientation(LinearLayout.VERTICAL);
        layout.setPadding(24,96,24,24);
        url = new EditText(this);
        url.setSingleLine();
        url.setSaveEnabled(false);
        url.setHint("Paste private HTTPS pairing URL");
        layout.addView(url);
        Button start = new Button(this), stop = new Button(this);
        start.setText("Start sharing"); stop.setText("Stop sharing");
        start.setOnClickListener(v -> start()); stop.setOnClickListener(v -> stop());
        layout.addView(start); layout.addView(stop);
        status = new TextView(this); status.setText("Off"); layout.addView(status);
        setContentView(layout);
    }

    private void start() {
        if (sharing) return;
        if (checkSelfPermission(Manifest.permission.ACCESS_FINE_LOCATION)!=PackageManager.PERMISSION_GRANTED) {
            requestPermissions(new String[]{Manifest.permission.ACCESS_FINE_LOCATION,Manifest.permission.ACCESS_COARSE_LOCATION},1);
            status.setText("Grant precise location, then tap Start."); return;
        }
        try {
            URI u = new URI(url.getText().toString().trim());
            if (!"https".equals(u.getScheme()) || u.getPort()!=8443 || u.getHost()==null ||
                !u.getHost().matches("[0-9.]+") || !InetAddress.getByName(u.getHost()).isSiteLocalAddress() ||
                u.getFragment()==null || !u.getFragment().matches("[A-Za-z0-9_-]{32}"))
                throw new IllegalArgumentException("Use the private Mac pairing URL");
            base="https://"+u.getHost()+":8443"; token=u.getFragment();
            sharing=true; int id=++generation; seq=0;
            locations.requestLocationUpdates(LocationManager.GPS_PROVIDER,500,0,this);
            Sensor sensor=sensors.getDefaultSensor(Sensor.TYPE_ROTATION_VECTOR);
            if (sensor!=null) sensors.registerListener(this,sensor,100000);
            exchange(id, "/start", new JSONObject());
        } catch(Exception e) { stop(); status.setText("Start failed: "+e.getMessage()); }
    }

    private static JSONObject post(String base,String token,String path,JSONObject data) throws Exception {
        HttpsURLConnection c=(HttpsURLConnection)new URL(base+path).openConnection();
        try {
            c.setInstanceFollowRedirects(false); c.setConnectTimeout(2000); c.setReadTimeout(2000);
            c.setRequestMethod("POST"); c.setDoOutput(true);
            c.setRequestProperty("Authorization","Bearer "+token);
            c.setRequestProperty("Content-Type","application/json");
            try(OutputStream out=c.getOutputStream()){out.write(data.toString().getBytes(StandardCharsets.UTF_8));}
            try(BufferedReader in=new BufferedReader(new InputStreamReader(c.getInputStream(),StandardCharsets.UTF_8))){
                return new JSONObject(in.readLine());
            }
        } finally {c.disconnect();}
    }
    private void exchange(int id,String path,JSONObject data) {
        final String host=base, secret=token;
        io.execute(()->{
            try {
                JSONObject result=post(host,secret,path,data);
                main.post(()->{
                    if(id!=generation)return;
                    session=result.optString("session",session);
                    status.setText("Sharing • GPS "+(pos==null?"waiting":"sampled")+" • compass "+(heading==null?"unavailable":"sampled"));
                    main.postDelayed(()->send(id),750);
                });
            } catch(Exception e){main.post(()->{if(id==generation){stop();status.setText("Connection failed. Check Wi-Fi, certificate and pairing.");}});}
        });
    }
    private void send(int id) {
        if(id!=generation || !sharing)return;
        try {
            double now=System.currentTimeMillis()/1000.;
            if(pos!=null && now-pos.getDouble("time")>10)pos=null;
            if(heading!=null && now-heading.getDouble("time")>5)heading=null;
            exchange(id,"/sample",new JSONObject().put("session",session).put("seq",++seq).put("sent",now)
                .put("position",pos==null?JSONObject.NULL:pos).put("heading",heading==null?JSONObject.NULL:heading));
        } catch(Exception e){stop();}
    }
    private void stop() {
        if (sharing) {
            try { locations.removeUpdates(this); } catch (SecurityException ignored) {}
            sensors.unregisterListener(this);
        }
        sharing=false; generation++;
        if(session!=null){
            final String old=session,host=base,secret=token;
            io.execute(()->{try{post(host,secret,"/stop",new JSONObject().put("session",old));}catch(Exception ignored){}});
        }
        session=null;pos=null;heading=null;status.setText("Off");
    }
    @Override protected void onPause(){super.onPause();stop();}
    @Override protected void onDestroy(){io.shutdown();super.onDestroy();}
    @Override public void onLocationChanged(Location l){
        pos=null;
        if(!sharing || l.isFromMockProvider() || !l.hasAccuracy() || !LocationManager.GPS_PROVIDER.equals(l.getProvider())) return;
        try {pos=new JSONObject().put("time",l.getTime()/1000.).put("lat",l.getLatitude()).put("lon",l.getLongitude()).put("accuracy",l.getAccuracy());}
        catch(Exception ignored){pos=null;}
    }
    @Override public void onProviderDisabled(String p){pos=null;}
    @Override public void onProviderEnabled(String p){}
    @Override public void onStatusChanged(String p,int status,Bundle extras){}
    @Override public void onAccuracyChanged(Sensor s,int accuracy){if(accuracy!=SensorManager.SENSOR_STATUS_ACCURACY_HIGH) heading=null;}
    @Override public void onSensorChanged(SensorEvent e){
        heading=null;
        if(!sharing || e.accuracy!=SensorManager.SENSOR_STATUS_ACCURACY_HIGH || e.values.length<5 ||
           !(e.values[4]>=0 && e.values[4]<=Math.toRadians(15)))return;
        float[] r=new float[9], angles=new float[3];
        SensorManager.getRotationMatrixFromVector(r,e.values);
        SensorManager.getOrientation(r,angles);
        if(Math.abs(angles[1])>0.52 || Math.abs(angles[2])>0.52)return;
        double stamp=System.currentTimeMillis()/1000.-(SystemClock.elapsedRealtimeNanos()-e.timestamp)/1e9;
        try{heading=new JSONObject().put("source","android.rotation_vector").put("reliable",true)
            .put("magnetic",(Math.toDegrees(angles[0])+360)%360).put("time",stamp);}
        catch(Exception ignored){heading=null;}
    }
}
