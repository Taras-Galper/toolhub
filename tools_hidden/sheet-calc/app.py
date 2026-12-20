"""Example ToolHub web tool: serves one page on the port given in $PORT."""
import os
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

PAGE = """<!doctype html><html><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Sheet Weight</title><style>
body{font:16px system-ui;background:#14161a;color:#e6e8eb;max-width:420px;margin:40px auto;padding:0 16px}
label{display:block;margin:12px 0 4px}input,select{width:100%;padding:8px;font:inherit;background:#23272f;color:inherit;border:1px solid #2e333d;border-radius:6px}
.out{margin-top:20px;font-size:28px;color:#f0a030;font-weight:700}</style></head><body>
<h2>Sheet weight</h2>
<label>Material</label><select id=m><option value=7.85>Steel (7.85)</option><option value=2.70>Aluminium (2.70)</option><option value=7.95>Stainless (7.95)</option></select>
<label>Thickness (mm)</label><input id=t type=number value=2>
<label>Width (mm)</label><input id=w type=number value=1250>
<label>Length (mm)</label><input id=l type=number value=2500>
<label>Quantity</label><input id=q type=number value=1>
<div class=out id=o></div>
<script>
const f=()=>{const kg=(+m.value)*(+t.value)*(+w.value)*(+l.value)/1e6*(+q.value);o.textContent=kg.toFixed(2)+' kg';};
document.querySelectorAll('input,select').forEach(e=>e.oninput=f);f();
</script></body></html>""".encode()


class H(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.end_headers()
        self.wfile.write(PAGE)

    def log_message(self, fmt, *args):
        print(fmt % args, flush=True)


port = int(os.environ.get("PORT", 8080))
print(f"Sheet calculator on port {port}", flush=True)
ThreadingHTTPServer(("0.0.0.0", port), H).serve_forever()
