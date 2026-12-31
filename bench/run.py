"""One measured move: fresh world, people using it, move, more use, stop, wait for the job queue, check.
usage: run.py <world number> <Move|build name|fail:<step>> <result.json> [--people 10] [--keep]"""
import argparse, json, pathlib, sys, time

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT / "bench"), str(ROOT / "move"), str(ROOT / "faults")]
from world import World, facts, last_in_line, memory, sh, spawn, stop
import subprocess
import mover, builds

p = argparse.ArgumentParser()
p.add_argument("world", type=int); p.add_argument("what"); p.add_argument("out")
p.add_argument("--people", type=int, default=6); p.add_argument("--pause", type=float, default=0.5)
p.add_argument("--before", type=float, default=6); p.add_argument("--after", type=float, default=8); p.add_argument("--keep", action="store_true")
o = p.parse_args()

def idle(seconds=1.5):
    a = [int(x) for x in open("/proc/stat").readline().split()[1:]]
    time.sleep(seconds)
    b = [int(x) for x in open("/proc/stat").readline().split()[1:]]
    return (b[3] + b[4] - a[3] - a[4]) / max(1, sum(b) - sum(a))


# a machine busy with something else measures that something else: wait up to 3 min for half the CPU to be free
# (one world needs about 2 GB of memory; without 3 GB free the run doesn't start at all)
last_in_line()
calm_by = time.time() + 180
while (idle() < 0.45 or memory()[0] < 3 << 30) and time.time() < calm_by:
    time.sleep(2)
if memory()[0] < 3 << 30:
    sys.exit(f"VOID {o.what}: only {memory()[0] >> 20} MB of memory free, 3 GB needed")
killed_before = memory()[1]
w = World(o.world).create()
try:
    (w.dir / "world.json").write_text(json.dumps(facts(w)))
    spawn([sys.executable, ROOT / "bench/load.py", o.world, o.people, o.pause], w.dir / "load.log", w.dir / "load.pid")
    time.sleep(o.before)
    if o.what.startswith("fail:"):
        broken = o.what[5:]
        class Failing(mover.Move):
            def step(self, name):
                super().step(name)
                if name == broken:
                    raise RuntimeError(f"planted failure after {name}")
        m = Failing(w)
    else:
        m = (mover.Move if o.what == "Move" else builds.BY_NAME[o.what])(w)
    result = m.run()
    time.sleep(o.after)
    stop(w.dir / "load.pid", wait=100)
    end, here = time.time() + 80, w.b if result["moved"] else w.a
    while time.time() < end:   # jobs are delayed by 2 s by the app itself
        waiting = [sh("redis-cli", "-p", here.redis, "zcard", f"hylolive:jobs:{s}").strip() for s in ("inactive", "active", "delayed")]
        if waiting == ["0"] * 3 and time.time() > end - 76:
            break
        time.sleep(0.5)
    c = subprocess.run([sys.executable, ROOT / "check/check.py", w.dir / "world.json", "--on", "b" if result["moved"] else "a"], capture_output=True, text=True)
    if c.returncode not in (0, 1):
        raise RuntimeError(c.stderr)
    ledger = [json.loads(l) for l in open(w.ledger)]
    waits = [round(e["end"] - e["t"], 2) for e in ledger]
    out = {"what": o.what, "symptom": getattr(m, "symptom", None), "move": result, "check": json.loads(c.stdout), "longest wait of one person": max(waits),
           "cpu idle at the end": round(idle(0.5), 2), "asked during pause": sum(1 for e in ledger if result.get("paused_at") and result["paused_at"] <= e["t"] <= result["switched_at"])}
    killed = memory()[1] - killed_before
    out["killed by the kernel meanwhile"] = killed
    if killed:   # says nothing about the move, good or bad: kept under another name, never counted
        o.out = o.out.removesuffix(".json") + ".void"
        o.what = "VOID, the kernel killed " + str(killed) + " process(es) for memory: " + o.what
    pathlib.Path(o.out).parent.mkdir(parents=True, exist_ok=True)
    pathlib.Path(o.out).write_text(json.dumps(out, indent=1, ensure_ascii=False))
    print(o.what, "moved" if result["moved"] else "stayed: " + result["why"], "pause", result["pause"], "trouble", {k: v["n"] for k, v in out["check"]["trouble"].items()}, json.dumps(out["check"]["counted"]))
finally:
    if not o.keep:
        w.destroy()
