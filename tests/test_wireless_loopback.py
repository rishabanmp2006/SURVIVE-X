"""Socket-level regression for authentication, framing and fix freshness."""
import socket
import threading
import time
import unittest

from hardware_sensors import LiveSensors
from wireless_gnss import WirelessGNSSReceiver, DEFAULT_TOKEN
from test_wireless_gnss import sentence


class WirelessLoopback(unittest.TestCase):
    def test_fragmented_auth_and_fix(self):
        sensors = LiveSensors()
        receiver = WirelessGNSSReceiver(sensors)
        listener = socket.socket()
        listener.bind(("127.0.0.1", 0))
        listener.listen()
        client = socket.create_connection(listener.getsockname())
        server, address = listener.accept()
        worker = threading.Thread(target=receiver._handle_connection, args=(server,address))
        worker.start()
        try:
            client.settimeout(2)
            client.sendall(b"AU")
            client.sendall(("TH " + DEFAULT_TOKEN + "\n").encode())
            self.assertEqual(client.recv(128), b"OK SURVIVEX_GNSS_READY\n")
            client.sendall(b"#STATUS HEARTBEAT\n")
            line = sentence("GPGGA,120000.00,1258.2954,N,07735.6736,E,1,08,0.9,912.4,M,0.0,M,,")
            client.sendall(line[:13])
            client.sendall(line[13:])
            deadline = time.monotonic() + 2
            while not sensors.gps().has_fix and time.monotonic() < deadline:
                time.sleep(.01)
            self.assertTrue(sensors.gps().has_fix)
            self.assertIsNotNone(receiver.last_fix_monotonic)
        finally:
            client.close()
            worker.join(2)
            receiver.close()
            listener.close()

    def test_outbound_rejects_invalid_ack(self):
        sensors = LiveSensors()
        receiver = WirelessGNSSReceiver(sensors)
        listener = socket.socket()
        listener.bind(("127.0.0.1", 0))
        listener.listen()
        client = socket.create_connection(listener.getsockname())
        server, address = listener.accept()
        worker = threading.Thread(target=receiver._handle_connection,
                                  args=(client, address, True))
        worker.start()
        server.sendall(b"OK impostor\n")
        worker.join(2)
        self.assertFalse(receiver.connected)
        server.close()
        listener.close()
        receiver.close()


if __name__ == "__main__":
    unittest.main()
