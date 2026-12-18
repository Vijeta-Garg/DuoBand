"""
Serial bridge for the sensor dashboard.

- Opens the Arduino's serial port (auto-detected, or pass --port COM5).
- Prints every line exactly as received, like the Arduino IDE Serial Monitor.
- Serves the dashboard at http://localhost:8765 and streams each line to it live.
- Keeps every line from this session, so refreshing the page loses nothing.
- Reconnects automatically if the Arduino is unplugged or reset.

Type in this window to send text to the Arduino (like the Serial Monitor's input box).
Special commands:
  :pause    release the COM port (e.g. so the Arduino IDE can upload a sketch)
  :resume   take the COM port back
  :quit     exit

Run:  python bridge.py            (auto-detect port)
      python bridge.py --port COM5 --baud 9600
"""

import argparse
import json
import os
import queue
import sys
import threading
import time
import webbrowser
from collections import deque
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import serial
import serial.tools.list_ports

HERE = os.path.dirname(os.path.abspath(__file__))
HTTP_PORT = 8765
PAGES = {"/": "index.html", "/index.html": "index.html",       # technical dashboard
         "/clinical": "clinical.html", "/clinical.html": "clinical.html"}  # clinical dashboard
HISTORY_MAX = 50000  # lines kept for page refreshes (~24 h at one line / 1.75 s)

# Common USB-serial chips used on Arduino boards
ARDUINO_VIDS = {0x2341, 0x2A03, 0x1A86, 0x0403, 0x10C4, 0x239A, 0x1B4F}

try:
    sys.stdout.reconfigure(errors="replace")
except Exception:
    pass


class Hub:
    """Holds the line history and fans new lines out to every open page."""

    def __init__(self):
        self.lock = threading.Lock()
        self.history = deque(maxlen=HISTORY_MAX)
        self.clients = set()
        self.status = {"state": "starting", "port": None}

    def add_line(self, text):
        msg = {"t": time.time() * 1000, "line": text}
        with self.lock:
            self.history.append(msg)
            for q in list(self.clients):
                q.put(("line", msg))

    def set_status(self, state, port=None):
        with self.lock:
            self.status = {"state": state, "port": port}
            for q in list(self.clients):
                q.put(("status", self.status))

    def subscribe(self):
        q = queue.Queue()
        with self.lock:
            snapshot = list(self.history)
            status = dict(self.status)
            self.clients.add(q)
        return q, snapshot, status

    def unsubscribe(self, q):
        with self.lock:
            self.clients.discard(q)


hub = Hub()
paused = threading.Event()
stop = threading.Event()
ser_lock = threading.Lock()
ser_ref = {"ser": None}


def find_port(preferred):
    if preferred:
        return preferred
    ports = list(serial.tools.list_ports.comports())
    for p in ports:
        if p.vid in ARDUINO_VIDS:
            return p.device
    for p in ports:
        d = (p.description or "").lower()
        if any(k in d for k in ("arduino", "ch340", "usb serial", "usb-serial", "cp210")):
            return p.device
    return None


def serial_loop(args):
    last_msg = None
    while not stop.is_set():
        if paused.is_set():
            time.sleep(0.3)
            continue
        port = find_port(args.port)
        if not port:
            if last_msg != "noport":
                print("[bridge] No Arduino found. Plug it in (or use --port COMx). Retrying...")
                last_msg = "noport"
            hub.set_status("waiting", None)
            time.sleep(2)
            continue
        try:
            ser = serial.Serial(port, args.baud, timeout=0.1)
        except serial.SerialException as e:
            if last_msg != "busy":
                print(f"[bridge] Can't open {port}: {e}")
                print("[bridge] Is the Arduino IDE Serial Monitor (or an upload) using it? Retrying...")
                last_msg = "busy"
            hub.set_status("busy", port)
            time.sleep(2)
            continue

        last_msg = None
        with ser_lock:
            ser_ref["ser"] = ser
        print(f"[bridge] Connected to {port} at {args.baud} baud")
        hub.set_status("connected", port)
        buf = b""
        try:
            while not stop.is_set() and not paused.is_set():
                chunk = ser.read(ser.in_waiting or 1)
                if not chunk:
                    continue
                buf += chunk
                # Only complete lines are passed on; a half line waits for the rest.
                while b"\n" in buf:
                    raw, buf = buf.split(b"\n", 1)
                    text = raw.rstrip(b"\r").decode("utf-8", errors="replace")
                    print(text, flush=True)
                    hub.add_line(text)
                if len(buf) > 4096:
                    buf = b""
        except (serial.SerialException, OSError) as e:
            print(f"[bridge] Lost connection: {e}. Reconnecting...")
        finally:
            with ser_lock:
                ser_ref["ser"] = None
            try:
                ser.close()
            except Exception:
                pass
            hub.set_status("paused" if paused.is_set() else "waiting", None)
        time.sleep(1)


def stdin_loop():
    for line in sys.stdin:
        cmd = line.rstrip("\r\n")
        if cmd == ":pause":
            paused.set()
            print("[bridge] Paused - COM port released. Type :resume to reconnect.")
            hub.set_status("paused", None)
        elif cmd == ":resume":
            paused.clear()
            print("[bridge] Resuming...")
        elif cmd == ":quit":
            stop.set()
            os._exit(0)
        else:
            with ser_lock:
                ser = ser_ref["ser"]
                if ser:
                    ser.write((cmd + "\n").encode())
                else:
                    print("[bridge] Not connected - nothing sent.")


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass  # keep the console showing only serial data

    def do_GET(self):
        path = self.path.split("?", 1)[0]
        if path in PAGES:
            with open(os.path.join(HERE, PAGES[path]), "rb") as f:
                body = f.read()
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)
        elif self.path == "/events":
            self.stream()
        else:
            self.send_error(404)

    def send_event(self, kind, data):
        self.wfile.write(f"event: {kind}\ndata: {json.dumps(data)}\n\n".encode())

    def stream(self):
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        q, snapshot, status = hub.subscribe()
        try:
            self.send_event("reset", {})
            self.send_event("history", snapshot)
            self.send_event("status", status)
            self.wfile.flush()
            while not stop.is_set():
                try:
                    kind, data = q.get(timeout=15)
                    self.send_event(kind, data)
                except queue.Empty:
                    self.wfile.write(b": keepalive\n\n")
                self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            pass
        finally:
            hub.unsubscribe(q)


def main():
    ap = argparse.ArgumentParser(description="Arduino serial -> dashboard bridge")
    ap.add_argument("--port", help="COM port, e.g. COM5 (default: auto-detect)")
    ap.add_argument("--baud", type=int, default=9600)
    ap.add_argument("--no-browser", action="store_true")
    args = ap.parse_args()

    server = ThreadingHTTPServer(("127.0.0.1", HTTP_PORT), Handler)
    server.daemon_threads = True
    url = f"http://localhost:{HTTP_PORT}"
    print(f"[bridge] Dashboard: {url}   Clinical view: {url}/clinical")
    print("[bridge] Serial output appears below. Type :pause to free the port for uploads, :quit to exit.")
    print("-" * 60)

    threading.Thread(target=serial_loop, args=(args,), daemon=True).start()
    threading.Thread(target=stdin_loop, daemon=True).start()
    if not args.no_browser:
        threading.Timer(0.8, lambda: webbrowser.open(url)).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\n[bridge] Stopped.")


if __name__ == "__main__":
    main()
