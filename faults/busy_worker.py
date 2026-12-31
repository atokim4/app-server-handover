"""The worker on A always holds a job, because Slack answers slowly: the move must give up, leave exactly ONE worker on A and
lose nothing. Then Slack is fast again, B is emptied, and a second move must go through with every job done once.
usage: busy_worker.py <world number> <result.json>     (a first version left a second worker behind here: 34 jobs ran twice)"""
import json, os, pathlib, shutil, subprocess, sys, time

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT / "bench"), str(ROOT / "move")]
from world import LAB, World, facts, last_in_line, memory, spawn, stop
import mover

last_in_line()
end = time.time() + 180
while memory()[0] < 3 << 30 and time.time() < end:
    time.sleep(2)
killed = memory()[1]
w = World(int(sys.argv[1])).create()
slow = pathlib.Path(str(w.sent) + ".slow")


class Impatient(mover.Move):
    def stop_worker_between_jobs(self, limit=6):
        super().stop_worker_between_jobs(limit)


def workers():
    n = []
    for p in pathlib.Path("/proc").glob("[0-9]*"):
        try:
            if b"worker.js" in (p / "cmdline").read_bytes() and f"PORT={w.a.app}\0".encode() in (p / "environ").read_bytes():
                n.append(int(p.name))
        except OSError:
            pass
    return n


try:
    (w.dir / "world.json").write_text(json.dumps(facts(w)))
    slow.write_text("8")
    spawn([sys.executable, ROOT / "bench/load.py", w.n, 6, 0.5], w.dir / "load.log", w.dir / "load.pid")
    time.sleep(9)
    first = Impatient(w).run()
    left = len(workers())
    slow.unlink()
    w.b.stop_all(); time.sleep(0.5)
    shutil.rmtree(w.b.home / "pg"); shutil.copytree(LAB / "template/pg-empty", w.b.home / "pg", copy_function=shutil.copy); os.chmod(w.b.home / "pg", 0o700)
    [f.unlink() for f in (w.b.home / "redis").iterdir()]   # the snapshot it took while following A
    shutil.rmtree(w.b.uploads, ignore_errors=True); w.b.envfile.unlink(missing_ok=True)
    w.b.start_stores()
    time.sleep(8)
    second = mover.Move(w).run()
    time.sleep(3); stop(w.dir / "load.pid", wait=60); time.sleep(10)
    c = subprocess.run([sys.executable, ROOT / "check/check.py", w.dir / "world.json"], capture_output=True, text=True)
    out = {"first": first, "workers on A after it": left, "second": second, "workers on A after that": len(workers()),
           "check": json.loads(c.stdout) if c.returncode in (0, 1) else c.stderr, "killed by the kernel meanwhile": memory()[1] - killed}
    good = not first["moved"] and left == 1 and second["moved"] and not out["workers on A after that"] and c.returncode == 0 and not out["killed by the kernel meanwhile"]
    pathlib.Path(sys.argv[2]).write_text(json.dumps(out, indent=1, ensure_ascii=False))
    print("OK" if good else "WRONG", "| first:", first.get("why"), "| workers left:", left, "| second moved:", second["moved"], second.get("why", ""), "| trouble:", out["check"]["trouble"] if c.returncode in (0, 1) else out["check"])
    sys.exit(0 if good else 1)
finally:
    for p in workers():
        os.kill(p, 9)
    w.destroy()
