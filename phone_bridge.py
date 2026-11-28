"""Developer-only paired HTTPS phone input. No discovery, forwarding or request logs."""
import hmac
import ipaddress
import json
import secrets
import ssl
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import navigation as nav


class PhoneBridge:
    def __init__(self, lan, cert, key, declination=None):
        self.interface = ipaddress.IPv4Interface(lan)
        if not any(self.interface.network.subnet_of(ipaddress.ip_network(cidr))
                   for cidr in ('10.0.0.0/8','172.16.0.0/12','192.168.0.0/16')):
            raise ValueError('Specify a private Wi-Fi interface address and subnet prefix')
        if self.interface.ip in (self.interface.network.network_address, self.interface.network.broadcast_address):
            raise ValueError('Use the Wi-Fi host address with its actual subnet prefix')
        if declination is not None and not (nav.finite_number(declination) and abs(declination)<=180):
            raise ValueError('Invalid local declination')
        self.declination = declination
        self.token = secrets.token_urlsafe(24)
        self.lock = threading.RLock()
        self.session = None
        self.last = 0
        self.cert, self.key = cert, key
        self.server = None
        self.reset()

    def reset(self):
        self.position = self.heading = self.preview = None
        self.preview_stamp = -1
        self.preview_value = None
        self.seq = self.pos_time = self.heading_time = -1
        self.pos_values = self.heading_value = None
        self.session = None

    def gps(self):
        with self.lock:
            if self.position and time.monotonic()-self.last < 4:
                return self.position
            return nav.GPSReading(0,0,has_fix=False,sensor_mode=nav.SensorMode.PHONE)

    def compass(self):
        with self.lock:
            return self.heading if time.monotonic()-self.last < 4 else None

    def experimental_heading(self):
        with self.lock:
            if time.monotonic()-self.last < 4 and nav.fresh_sample(self.preview_stamp,time.time(),3):
                return self.preview
            return None

    def _preview(self, obj, now):
        if not isinstance(obj, dict) or obj.get('absolute') is not True:
            return None
        if obj.get('source') not in ('deviceorientationabsolute','deviceorientation','webkitCompassHeading'):
            return None
        stamp, degrees = obj.get('time'), obj.get('degrees')
        if not (nav.fresh_sample(stamp,now,3) and stamp >= self.preview_stamp
                and nav.finite_number(degrees) and 0 <= degrees < 360):
            return None
        if stamp == self.preview_stamp and degrees != self.preview_value:
            return None
        self.preview_stamp, self.preview_value = stamp, degrees
        return degrees

    def receive(self, path, data):
        with self.lock:
            if path == '/start':
                self.reset()
                self.session = secrets.token_urlsafe(18)
                return {'session':self.session}
            if not self.session or data.get('session') != self.session:
                raise ValueError('Pair again')
            if path == '/stop':
                self.reset()
                return {}
            n = data.get('seq')
            now = time.time()
            if path != '/sample' or type(n) is not int or n <= self.seq or not nav.fresh_sample(data.get('sent'),now,4):
                raise ValueError('Old or invalid packet; check automatic clocks')
            self.seq = n
            self.position = self._position(data.get('position'), now)
            self.heading = self._heading(data.get('heading'), now)
            self.preview = self._preview(data.get('preview'), now)
            self.last = time.monotonic()
            return {'previewAccepted':self.preview is not None}

    def _position(self, obj, now):
        if not isinstance(obj, dict):
            return None
        stamp, accuracy = obj.get('time'), obj.get('accuracy')
        lat, lon = obj.get('lat'), obj.get('lon')
        if not (nav.fresh_sample(stamp, now, 10) and stamp >= self.pos_time
                and nav.finite_number(accuracy) and accuracy > 0 and nav.validate_wgs84(lat, lon)[0]):
            return None
        values = (lat, lon, accuracy)
        if stamp == self.pos_time and values != self.pos_values:
            return None
        self.pos_time, self.pos_values = stamp, values
        # NavigationState reports poor accuracy without publishing live guidance.
        return nav.GPSReading(lat, lon, timestamp=stamp, accuracy_m=accuracy, sensor_mode=nav.SensorMode.PHONE)

    def _heading(self, obj, now):
        if not isinstance(obj, dict) or self.declination is None:
            return None
        stamp, degrees = obj.get('time'), obj.get('magnetic')
        if not (obj.get('source') == 'android.rotation_vector' and obj.get('reliable') is True
                and nav.fresh_sample(stamp, now, 5) and stamp >= self.heading_time
                and nav.finite_number(degrees) and 0 <= degrees < 360):
            return None
        if stamp == self.heading_time and degrees != self.heading_value:
            return None
        self.heading_time, self.heading_value = stamp, degrees
        return nav.CompassReading(degrees, stamp, True)

    def start(self, port=8443):
        bridge = self
        html_path = Path(__file__).resolve().parent / 'tools' / 'web' / 'phone_share.html'
        if not html_path.exists():
            html_path = Path(__file__).with_name('phone_share.html')
        page = html_path.read_bytes()
        tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        tls.load_cert_chain(self.cert,self.key)
        class Server(ThreadingHTTPServer):
            def verify_request(self, sock, peer):
                return ipaddress.ip_address(peer[0]) in bridge.interface.network
            def get_request(self):
                sock, address = super().get_request()
                sock.settimeout(3)
                return tls.wrap_socket(sock,server_side=True,do_handshake_on_connect=False), address
        class Handler(BaseHTTPRequestHandler):
            def log_message(self,*args): pass
            def reply(self, code, body, media='application/json'):
                self.send_response(code)
                self.send_header('Content-Type',media)
                self.send_header('Content-Length',str(len(body)))
                self.send_header('Cache-Control','no-store')
                self.send_header('Referrer-Policy','no-referrer')
                self.send_header('Content-Security-Policy',"default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; connect-src 'self'; frame-ancestors 'none'")
                self.end_headers()
                self.wfile.write(body)
            def do_GET(self):
                if self.path=='/': self.reply(200,page,'text/html; charset=utf-8')
                else: self.reply(404,b'{}')
            def do_POST(self):
                if not hmac.compare_digest(self.headers.get('Authorization','').encode(), ('Bearer '+bridge.token).encode()):
                    return self.reply(403,b'{}')
                try:
                    length = int(self.headers.get('Content-Length','0'))
                    if not 0 < length <= 2048: raise ValueError('Invalid size')
                    data = json.loads(self.rfile.read(length))
                    if not isinstance(data,dict): raise ValueError('Invalid packet')
                    result = bridge.receive(self.path,data)
                except (ValueError, RecursionError):
                    return self.reply(400,b'{"error":"Stale or invalid packet. Check clocks and restart sharing."}')
                self.reply(200,json.dumps(result).encode())
        self.server = Server((str(self.interface.ip),port), Handler)
        self.thread = threading.Thread(target=self.server.serve_forever,daemon=True)
        self.thread.start()
        print(f'Private pairing URL: https://{self.interface.ip}:{self.server.server_port}/#{self.token}',flush=True)

    def close(self):
        if self.server:
            self.server.shutdown()
            self.server.server_close()
            self.thread.join(2)
        with self.lock:
            self.reset()
