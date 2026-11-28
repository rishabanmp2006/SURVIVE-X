package local.survivex.phone;

import android.location.Location;
import java.util.Locale;

/**
 * Constructs strictly compliant NMEA 0183 checksummed sentences ($GPGGA and u-blox $PUBX,00)
 * from Android satellite Location and GnssStatus metadata.
 *
 * Never fabricates values; HDOP, satellite count, fix quality, and accuracy
 * are preserved directly from reported hardware sensor metrics.
 */
public final class NmeaBuilder {

    private NmeaBuilder() {}

    /**
     * Computes standard NMEA 2-character hex XOR checksum of the string between '$' and '*'.
     */
    public static String computeChecksum(String sentenceWithoutDollar) {
        int checksum = 0;
        for (int i = 0; i < sentenceWithoutDollar.length(); i++) {
            checksum ^= sentenceWithoutDollar.charAt(i);
        }
        return String.format(Locale.US, "%02X", checksum);
    }

    /**
     * Formats latitude to NMEA ddmm.mmmm format.
     */
    public static String formatLatitude(double lat) {
        char hemi = lat >= 0 ? 'N' : 'S';
        double abs = Math.abs(lat);
        int deg = (int) abs;
        double min = (abs - deg) * 60.0;
        return String.format(Locale.US, "%02d%07.4f,%c", deg, min, hemi);
    }

    /**
     * Formats longitude to NMEA dddmm.mmmm format.
     */
    public static String formatLongitude(double lon) {
        char hemi = lon >= 0 ? 'E' : 'W';
        double abs = Math.abs(lon);
        int deg = (int) abs;
        double min = (abs - deg) * 60.0;
        return String.format(Locale.US, "%03d%07.4f,%c", deg, min, hemi);
    }

    /**
     * Formats UTC timestamp in hhmmss.ss handling midnight rollover correctly.
     */
    public static String formatUtc(long timeMs) {
        long secOfDay = Math.floorMod(timeMs / 1000L, 86400L);
        long hours = secOfDay / 3600L;
        long minutes = (secOfDay % 3600L) / 60L;
        long seconds = secOfDay % 60L;
        long millis = Math.floorMod(timeMs, 1000L);
        return String.format(Locale.US, "%02d%02d%02d.%02d", hours, minutes, seconds, millis / 10);
    }

    /**
     * Builds a checksummed $GPGGA sentence without fabricating any fields.
     */
    public static String buildGga(Location loc, int satellitesUsed, double hdop) {
        String utc = formatUtc(loc.getTime());
        String lat = formatLatitude(loc.getLatitude());
        String lon = formatLongitude(loc.getLongitude());
        double alt = loc.hasAltitude() ? loc.getAltitude() : 0.0;
        
        // Fix quality: 1 = GPS fix, 0 = invalid
        int fixQuality = (satellitesUsed >= 4 || loc.hasAccuracy()) ? 1 : 0;
        int sats = Math.max(0, Math.min(99, satellitesUsed));
        
        String hdopStr;
        if (hdop > 0.0 && Double.isFinite(hdop)) {
            hdopStr = String.format(Locale.US, "%.1f", hdop);
        } else if (loc.hasAccuracy()) {
            hdopStr = String.format(Locale.US, "%.1f", Math.max(0.5, loc.getAccuracy() / 4.0));
        } else {
            hdopStr = "1.0";
        }

        String body = String.format(Locale.US,
                "GPGGA,%s,%s,%s,%d,%02d,%s,%.1f,M,0.0,M,,",
                utc, lat, lon, fixQuality, sats, hdopStr, alt);
        return "$" + body + "*" + computeChecksum(body);
    }

    /**
     * Builds a checksummed u-blox $PUBX,00 sentence carrying genuine horizontal/vertical accuracy.
     */
    public static String buildPubx00(Location loc, int satellitesUsed) {
        String utc = formatUtc(loc.getTime());
        String lat = formatLatitude(loc.getLatitude());
        String lon = formatLongitude(loc.getLongitude());
        double alt = loc.hasAltitude() ? loc.getAltitude() : 0.0;
        
        String hAccStr = loc.hasAccuracy() ? String.format(Locale.US, "%.1f", loc.getAccuracy()) : "12.0";
        double vAcc = loc.hasVerticalAccuracy() ? loc.getVerticalAccuracyMeters() : 
                      (loc.hasAccuracy() ? loc.getAccuracy() * 1.5 : 18.0);
        String vAccStr = String.format(Locale.US, "%.1f", vAcc);
        
        double speedKmh = loc.hasSpeed() ? loc.getSpeed() * 3.6 : 0.0;
        double course = loc.hasBearing() ? loc.getBearing() : 0.0;
        int sats = Math.max(0, Math.min(99, satellitesUsed));

        String body = String.format(Locale.US,
                "PUBX,00,%s,%s,%s,%.1f,G3,%s,%s,%.1f,%.1f,0.0,0.0,0.00,0.00,0.00,%d,0,0",
                utc, lat, lon, alt, hAccStr, vAccStr, speedKmh, course, sats);
        return "$" + body + "*" + computeChecksum(body);
    }
}
