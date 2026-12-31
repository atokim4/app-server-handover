"""Adds up a folder of results from run.py and says whether the bar is met. usage: summary.py <folder>"""
import collections, json, pathlib, statistics, sys

rs = [json.loads(f.read_text()) for f in sorted(pathlib.Path(sys.argv[1]).glob("*.json"))]
moves = [r for r in rs if r["what"] == "Move"]
faults = [r for r in rs if r["symptom"]]
controls = [r for r in rs if r["what"].startswith("Harmless")]
back = [r for r in rs if r["what"].startswith("fail:")]
ok = lambda r: r["move"]["moved"] and not r["check"]["trouble"]
total = collections.Counter()
for r in moves:
    total.update(r["check"]["counted"]["accepted"])
    for k in ("sessions", "phones"):
        total[k] += r["check"]["counted"][k]
pauses = [r["move"]["pause"] for r in moves]
print(f"moves without trouble: {sum(map(ok, moves))} of {len(moves)}")
if moves:
    print(f"  accepted: {dict(total)}; writes {sum(total[k] for k in ('post', 'comment', 'react', 'upload'))}")
    print(f"  pause: median {statistics.median(pauses):.2f} s, longest {max(pauses):.2f} s; longest wait of one person {max(r['longest wait of one person'] for r in moves):.2f} s")
    print(f"  actions begun during a pause: {sum(r['asked during pause'] for r in moves)}")
    print(f"  tries until the worker held no job: {[r['move']['worker_looks'] for r in moves]}")
for r in faults:
    t = r["check"]["trouble"]
    print(f"fault {r['what']}: {'SEEN' if r['symptom'] in t else 'MISSED'} as {r['symptom']} ({t.get(r['symptom'], {}).get('n', 0)}); also {({k: v['n'] for k, v in t.items() if k != r['symptom']})}")
print(f"controls left alone: {sum(map(ok, controls))} of {len(controls)}")
print(f"planted failures with server A back at work and nothing wrong: {sum(not r['move']['moved'] and not r['check']['trouble'] and not r['move']['way back failed at'] for r in back)} of {len(back)}")
void = sorted(f.name for f in pathlib.Path(sys.argv[1]).glob("*.void"))
print(f"void runs, not counted (the kernel killed something for memory): {void or 'none'}")
met = moves and all(map(ok, moves + controls)) and all(r["symptom"] in r["check"]["trouble"] for r in faults)
sys.exit(0 if met else 1)
