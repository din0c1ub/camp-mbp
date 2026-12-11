"""Round 11 (Round 40) coding check: 7 small Python tasks with hidden tests, run against whichever model the server has loaded.
Usage: python3 codebench.py <name>   (results in ~/moe-exp/logs11/<name>_result.json; generated code runs in a throwaway
folder under ~/moe-exp/sandbox11 with a 20 s timeout, no network if bwrap is available)."""
import json, re, shutil, subprocess, sys, time, urllib.request, pathlib
EXP = pathlib.Path.home() / "moe-exp"; L = EXP / "logs11"; SB = EXP / "sandbox11"; PORT = 8099
TASKS = [
 ("parse_duration", "Write a Python function `parse_duration(s: str) -> int` that turns strings like '1h30m15s', '45m', '2h' or '90s' into a "
  "number of seconds. Raise ValueError for empty or malformed input such as '', 'h', '5x' or '1h1h'.",
  "from solution import parse_duration as f\nassert f('1h30m15s')==5415\nassert f('45m')==2700\nassert f('2h')==7200\nassert f('90s')==90\n"
  "for bad in ('', 'h', '5x', '1h1h'):\n    try:\n        f(bad); raise SystemExit('no error for '+repr(bad))\n    except ValueError: pass\n"),
 ("merge_intervals", "Write `merge_intervals(intervals: list[tuple[int,int]]) -> list[tuple[int,int]]` that merges overlapping or touching "
  "closed intervals and returns them sorted. The input may be unsorted and may be empty.",
  "from solution import merge_intervals as f\nassert f([])==[]\nassert f([(5,6),(1,3),(2,4)])==[(1,4),(5,6)]\nassert f([(1,2),(2,3)])==[(1,3)]\n"
  "assert f([(1,10),(2,3)])==[(1,10)]\n"),
 ("roman", "Write `to_roman(n: int) -> str` and `from_roman(s: str) -> int` for 1..3999 using standard subtractive notation.",
  "from solution import to_roman, from_roman\nassert to_roman(1994)=='MCMXCIV'\nassert to_roman(3999)=='MMMCMXCIX'\nassert from_roman('XLII')==42\n"
  "assert all(from_roman(to_roman(i))==i for i in range(1,4000))\n"),
 ("lru", "Write a class `LRUCache` with `__init__(self, capacity: int)`, `get(self, key)` returning the value or -1, and `put(self, key, value)`. "
  "Evict the least recently used key when over capacity; get counts as a use.",
  "from solution import LRUCache\nc=LRUCache(2)\nc.put(1,1);c.put(2,2)\nassert c.get(1)==1\nc.put(3,3)\nassert c.get(2)==-1\nc.put(4,4)\n"
  "assert c.get(1)==-1 and c.get(3)==3 and c.get(4)==4\nc.put(3,30)\nassert c.get(3)==30\n"),
 ("meminfo", "Write `available_mb(text: str) -> int` that takes the text of Linux /proc/meminfo and returns MemAvailable in whole megabytes "
  "(kB // 1024). Raise KeyError if MemAvailable is missing.",
  "from solution import available_mb as f\nt='MemTotal:        8037888 kB\\nMemFree:          131072 kB\\nMemAvailable:    7503872 kB\\n'\n"
  "assert f(t)==7328\ntry:\n    f('MemTotal: 1 kB\\n'); raise SystemExit('no KeyError')\nexcept KeyError: pass\n"),
 ("fix_bug", "This function should return the moving averages of `xs` over windows of size `k` (one value per full window), but it has bugs. "
  "Return a corrected version with the same name and signature.\n\n```python\ndef moving_average(xs, k):\n    out = []\n"
  "    s = sum(xs[:k])\n    for i in range(k, len(xs)):\n        out.append(s / k)\n        s += xs[i] - xs[i - k + 1]\n    return out\n```",
  "from solution import moving_average as f\nassert f([1,2,3,4,5],2)==[1.5,2.5,3.5,4.5]\nassert f([1,2,3],3)==[2.0]\nassert f([1,2],3)==[]\n"
  "assert f([4,4,4,4],1)==[4.0,4.0,4.0,4.0]\n"),
 ("log_tail", "Write `last_errors(path: str, n: int) -> list[str]` that returns the last `n` lines of the text file at `path` that contain "
  "the word ERROR (case-sensitive), oldest first, without trailing newlines. Work on files larger than memory (stream the file).",
  "import tempfile, os\nfrom solution import last_errors as f\np=os.path.join(tempfile.mkdtemp(),'x.log')\n"
  "open(p,'w').write('\\n'.join(('ERROR %d' % i) if i % 3 == 0 else ('ok %d' % i) for i in range(30))+'\\n')\n"
  "assert f(p,2)==['ERROR 24','ERROR 27']\nassert f(p,100)[0]=='ERROR 0' and len(f(p,100))==10\nassert f(p,0)==[]\n"),
]
SYSTEM = "You are a careful Python programmer. Reply with one ```python code block containing the complete solution module and nothing else."

def call(path, body, timeout):
    req = urllib.request.Request(f"http://127.0.0.1:{PORT}{path}", json.dumps(body).encode(), {"Content-Type": "application/json"})
    return json.load(urllib.request.urlopen(req, timeout=timeout))
def sandbox_cmd(d):
    if shutil.which("bwrap"):
        return ["bwrap", "--ro-bind", "/", "/", "--bind", str(d), str(d), "--tmpfs", "/tmp", "--unshare-net", "--die-with-parent",
                "--chdir", str(d), "timeout", "20", "python3", "-I", "test.py"]
    return ["timeout", "20", "python3", "test.py"]

def main(name):
    L.mkdir(exist_ok=True); rows = []
    for key, task, test in TASKS:
        t0 = time.time()
        r = call("/v1/chat/completions", {"messages": [{"role": "system", "content": SYSTEM}, {"role": "user", "content": task}],
                 "max_tokens": 900, "temperature": 0.2, "top_p": 0.9, "seed": 7, "cache_prompt": False}, 3 * 3600)
        wall = time.time() - t0; ans = r["choices"][0]["message"]["content"]; t = r.get("timings", {})
        m = re.findall(r"```(?:python|py)?\s*\n(.*?)```", ans, re.S); code = max(m, key=len) if m else ans
        d = SB / name / key; shutil.rmtree(d, ignore_errors=True); d.mkdir(parents=True)
        (d / "solution.py").write_text(code); (d / "test.py").write_text("import sys; sys.path.insert(0, '.')\n" + test)
        p = subprocess.run(sandbox_cmd(d), capture_output=True, text=True, cwd=d)
        rows.append({"task": key, "passed": p.returncode == 0, "err": (p.stderr or p.stdout)[-400:], "wall_s": round(wall),
                     "gen_tokens": t.get("predicted_n"), "gen_tok_s": t.get("predicted_per_second"), "read_tok_s": t.get("prompt_per_second"),
                     "answer": ans})
        print(json.dumps({k: v for k, v in rows[-1].items() if k not in ("answer",)})[:500], flush=True)
    (L / f"{name}_result.json").write_text(json.dumps({"model": name, "passed": sum(r["passed"] for r in rows), "of": len(rows),
        "total_wall_s": sum(r["wall_s"] for r in rows), "tasks": rows}, indent=1))

if __name__ == "__main__":
    main(sys.argv[1])
