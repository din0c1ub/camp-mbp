"""Keep-alive proxy for Qwen Code -> the MBP's llama-swap (Round 45).
Problem: the MBP can take 5-20 min before the first token. Qwen Code's HTTP client gives up after ~5 min with no bytes (ETIMEDOUT),
retries, and the cancelled request throws away the model's reused prompt, so every retry re-reads ~7.4k tokens.
Fix: answer streaming requests at once with SSE headers, send ': keepalive' comments every 20 s until the MBP's first chunk arrives,
then pass the stream through unchanged. Listens on 127.0.0.1 only.  Usage: python3 keepalive-proxy.py [port]"""
import http.client, http.server, json, queue, sys, threading
UPSTREAM_HOST, UPSTREAM_PORT = "MBP_TAILSCALE_IP", 8090
PORT = int(sys.argv[1]) if len(sys.argv) > 1 else 8091
DUMP = sys.argv[2] if len(sys.argv) > 2 else None   # optional: save the last request body here (debugging)

class H(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    def log_message(self, *a): pass

    def _upstream(self, method, body):
        c = http.client.HTTPConnection(UPSTREAM_HOST, UPSTREAM_PORT, timeout=6 * 3600)
        hdrs = {k: v for k, v in self.headers.items() if k.lower() not in ("host", "content-length", "connection")}
        c.request(method, self.path, body=body, headers=hdrs)
        return c, c.getresponse()

    def do_GET(self):
        c, r = self._upstream("GET", None); data = r.read()
        self.send_response(r.status)
        for k, v in r.getheaders():
            if k.lower() not in ("transfer-encoding", "connection", "content-length"): self.send_header(k, v)
        self.send_header("Content-Length", str(len(data))); self.end_headers(); self.wfile.write(data); c.close()

    def do_POST(self):
        body = self.rfile.read(int(self.headers.get("Content-Length", 0)))
        if DUMP:
            open(DUMP, "wb").write(body)
        try: stream = bool(json.loads(body or b"{}").get("stream"))
        except Exception: stream = False
        if not stream:
            c, r = self._upstream("POST", body); data = r.read()
            self.send_response(r.status); self.send_header("Content-Type", r.getheader("Content-Type", "application/json"))
            self.send_header("Content-Length", str(len(data))); self.end_headers(); self.wfile.write(data); c.close(); return
        q = queue.Queue()
        def pump():
            try:
                c, r = self._upstream("POST", body)
                if r.status != 200:
                    q.put(("err", r.status, r.read())); return
                while True:
                    b = r.read1(65536)
                    if not b: break
                    q.put(("data", b))
            except Exception as ex:
                q.put(("err", 502, str(ex).encode()))
            finally:
                q.put(("end", None))
        threading.Thread(target=pump, daemon=True).start()
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream"); self.send_header("Cache-Control", "no-cache")
        self.send_header("Transfer-Encoding", "chunked"); self.end_headers()
        def chunk(b):
            self.wfile.write(f"{len(b):x}\r\n".encode() + b + b"\r\n"); self.wfile.flush()
        try:
            while True:
                try: item = q.get(timeout=20)
                except queue.Empty:
                    chunk(b": keepalive\n\n"); continue
                if item[0] == "data": chunk(item[1])
                elif item[0] == "err":
                    msg = json.dumps({"error": {"message": f"upstream {item[1]}: {item[2][:500].decode('utf-8', 'replace')}"}})
                    chunk(f"data: {msg}\n\n".encode())
                else: break
            self.wfile.write(b"0\r\n\r\n"); self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError):
            pass

http.server.ThreadingHTTPServer(("127.0.0.1", PORT), H).serve_forever()
