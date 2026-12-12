"""Round 45: Qwen4-35B-A3B UD-Q5_K_XL on the M1 Max (Metal), the same two tests the MBP got: the fresh ~2k-token writing test
and the 8k hidden-notes read. Starts Homebrew llama-server on 127.0.0.1:8092 only, then stops it."""
import json, re, subprocess, sys, time, urllib.request, pathlib
H = pathlib.Path.home(); D = H / "qwen-tools" / "m1"; D.mkdir(parents=True, exist_ok=True)
MODEL = H / "llm-models/qwen4-q5kxl/Qwen4-35B-A3B-UD-Q5_K_XL-00001-of-00002.gguf"
BOOK = (D / "sherlock-1661.txt").read_text(encoding="utf-8", errors="replace")
PORT = 8092; SAMPLING = {"temperature": 0.7, "top_p": 0.8, "top_k": 20, "presence_penalty": 1.5, "seed": 42}
def call(path, body, timeout=3600):
    req = urllib.request.Request(f"http://127.0.0.1:{PORT}{path}", json.dumps(body).encode(), {"Content-Type": "application/json"})
    return json.load(urllib.request.urlopen(req, timeout=timeout))
def ask(content, max_tokens):
    t0 = time.time(); r = call("/v1/chat/completions", dict(messages=[{"role": "user", "content": content}], max_tokens=max_tokens, cache_prompt=False, **SAMPLING))
    t = r.get("timings", {})
    return {"prompt_tokens": t.get("prompt_n"), "read_tok_s": t.get("prompt_per_second"), "gen_tokens": t.get("predicted_n"),
            "gen_tok_s": t.get("predicted_per_second"), "wall_s": round(time.time() - t0, 1)}, r["choices"][0]["message"]["content"].strip()
srv = subprocess.Popen(["llama-server", "-m", str(MODEL), "--host", "127.0.0.1", "--port", str(PORT), "-ngl", "99", "-c", "32768",
                        "-fa", "on", "-ctk", "q8_0", "-ctv", "q8_0", "--no-webui", "--reasoning", "off", "-np", "1"],
                       stdout=open(D / "server.log", "w"), stderr=subprocess.STDOUT)
t0 = time.time()
try:
    while True:
        try:
            if b'"ok"' in urllib.request.urlopen(f"http://127.0.0.1:{PORT}/health", timeout=5).read(): break
        except Exception: pass
        if srv.poll() is not None: sys.exit("server exited: see " + str(D / "server.log"))
        time.sleep(2)
    out = {"load_s": round(time.time() - t0)}
    i = BOOK.find("A SCANDAL IN BOHEMIA")
    m, a = ask("Below is the opening of a story.\n\n<text>\n" + BOOK[i:i + 8000] + "\n</text>\n\nCopy out, word for word, the first five sentences of the story, then say in one sentence who the King of Bohemia is.", 220)
    out["fresh_write"] = {**m, "quote_ok": "the woman" in re.sub(r"[*_`\"]", "", a.lower()), "answer": a}
    book = BOOK[i:]; ntok = lambda s: len(call("/tokenize", {"content": s})["tokens"]); chars = int(7500 * 3.9)
    for _ in range(4):
        n = ntok(book[:chars])
        if abs(n - 7500) <= 150: break
        chars = int(chars * 7500 / n)
    paras = book[:chars].split("\n\n")
    for frac, note in sorted([(0.10, "Camp note: the brass key to the boathouse is kept inside a blue teapot on the third shelf."),
                              (0.50, "Camp note: the night watchman is named Orrin Talbot, and he only drinks chicory coffee."),
                              (0.90, "Camp note: the password for the lookout tower is heron-forty-two.")], reverse=True):
        paras.insert(max(1, int(len(paras) * frac)), note)
    Q = ("Answer these questions using only the text above. Answer briefly, one numbered line each.\n1. Where is the brass key to the boathouse kept?\n"
         "2. What is the night watchman's name, and what does he drink?\n3. What is the password for the lookout tower?\n"
         "4. Which camp note appears first in the text: the boathouse key, the night watchman, or the lookout password?")
    m, a = ask("Below is a long text with a few short camp notes hidden in it.\n\n<text>\n" + "\n\n".join(paras) + "\n</text>\n\n" + Q, 200)
    al = re.sub(r"[*_`\"]", "", a.lower()); l4 = next((l for l in al.splitlines() if l.strip().startswith("4")), al)
    pos = {k: min([l4.find(w) for w in ws if l4.find(w) >= 0] or [10**6]) for k, ws in {"key": ("boathouse", "key", "teapot"), "watch": ("watchman", "orrin"), "pw": ("password", "lookout", "heron")}.items()}
    sc = {"teapot": "teapot" in al, "orrin_chicory": "orrin" in al and "chicory" in al, "password": "heron-forty-two" in al or "heron forty two" in al,
          "key_first": min(pos, key=pos.get) == "key" and pos["key"] < 10**6}
    out["read_8k"] = {**m, "score": sc, "correct": sum(sc.values()), "answer": a}
    (D / "result.json").write_text(json.dumps(out, indent=1)); print(json.dumps(out, indent=1))
finally:
    srv.terminate(); srv.wait(timeout=60)
