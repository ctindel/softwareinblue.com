from http.server import BaseHTTPRequestHandler, HTTPServer
import os
D='/private/tmp/claude-501/s/030431507006/scratchpad/viral/clipG/img'
class H(BaseHTTPRequestHandler):
    def _c(self):
        self.send_header('Access-Control-Allow-Origin','*'); self.send_header('Access-Control-Allow-Methods','POST,OPTIONS')
        self.send_header('Access-Control-Allow-Headers','*'); self.send_header('Access-Control-Allow-Private-Network','true')
    def do_OPTIONS(self): self.send_response(204); self._c(); self.end_headers()
    def do_POST(self):
        n=int(self.headers['Content-Length']); name=os.path.basename(self.path.strip('/'))
        open(os.path.join(D,name),'wb').write(self.rfile.read(n)); self.send_response(200); self._c(); self.end_headers(); self.wfile.write(b'ok')
    def log_message(self,*a): pass
HTTPServer(('127.0.0.1',8765),H).serve_forever()
