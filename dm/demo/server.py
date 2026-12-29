import os
from http.server import BaseHTTPRequestHandler, HTTPServer
class H(BaseHTTPRequestHandler):
    def do_GET(self):
        bad = os.environ["BROKEN"] == "1" and self.path == "/health"
        self.send_response(500 if bad else 200); self.end_headers()
        self.wfile.write(f"version {os.environ['VERSION']}\n".encode())
HTTPServer(("", 5000), H).serve_forever()
