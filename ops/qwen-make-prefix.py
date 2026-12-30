"""Build the MBP coder's saved state for Qwen Code's fixed prompt (Round 45).
Qwen Code's request = system prompt + tools + a first user message whose early parts (skills list) never change, followed by
parts that do (today's date, the folder tree, the question). The model can only rewind to a checkpoint, so the saved state must
end BEFORE the first changing part. This sends just the fixed part (taken from a captured request) and saves the slot.
Usage: python3 make-prefix.py [captured-request.json]   (capture with: keepalive-proxy.py 8091 <file>)"""
import json, sys, time, urllib.request
API = "http://MBP_TAILSCALE_IP:8090"
req = json.load(open(sys.argv[1] if len(sys.argv) > 1 else __import__("os").path.expanduser("~/qwen-tools/last-request.json")))
msgs = req["messages"]; user = msgs[1]
parts = user["content"] if isinstance(user["content"], list) else [{"type": "text", "text": user["content"]}]
fixed = []
for p in parts:
    if "Today's date is" in p.get("text", ""): break
    fixed.append(p)
body = {"model": "coder", "messages": [msgs[0], {"role": "user", "content": fixed}], "tools": req.get("tools", []),
        "max_tokens": 1, "stream": False, "cache_prompt": True}
print(f"fixed parts: {len(fixed)} of {len(parts)}", flush=True)
t0 = time.time()
r = json.load(urllib.request.urlopen(urllib.request.Request(API + "/v1/chat/completions", json.dumps(body).encode(),
                                                           {"Content-Type": "application/json"}), timeout=4 * 3600))
print("prompt tokens", r.get("timings", {}).get("prompt_n"), "in", round(time.time() - t0), "s", flush=True)
s = urllib.request.urlopen(urllib.request.Request(API + "/upstream/coder/slots/0?action=save",
                           json.dumps({"filename": "qwencode-prefix.bin"}).encode(), {"Content-Type": "application/json"}), timeout=120).read()
print("saved:", s.decode(), flush=True)
