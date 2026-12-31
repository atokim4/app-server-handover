"""Three moves that end badly on one server A, then one that must go through. After each: is A completely back at work?
1. Redis fails while the worker is frozen for a look   2. Ctrl-C during the pause   3. kill during the rehearsal
4. kill right after the worker was ended, while it is still dying   Then a visitor's upload breaks off and somebody has a tab open with a
stream of updates: the last move must wait for neither.
usage: interrupted.py <world number> <result.json>    (a hostile reader's list: 1 left the worker frozen, 2 left every visitor waiting)"""
import json, os, pathlib, shutil, signal, socket, subprocess, sys, time, urllib.request

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT / "bench"), str(ROOT / "move")]
from world import LAB, World, alive, facts, last_in_line, memory, spawn, stop
import mover

last_in_line()
end = time.time() + 180
while memory()[0] < 3 << 30 and time.time() < end:
    time.sleep(2)
killed = memory()[1]
w = World(int(sys.argv[1])).create()


class RedisFails(mover.Move):
    def jobs_in_hand(self, ns):
        raise RuntimeError("redis-cli failed, planted")


def dying():
    """The worker was frozen and is not any more: at this moment the mover has just ended it (or let it go on)."""
    global was
    pidfile = w.a.home / "run/worker.pid"
    try:
        now = pathlib.Path(f"/proc/{int(pidfile.read_text())}/stat").read_text().rsplit(")", 1)[1].split()[0]
    except (OSError, ValueError):
        now = "gone"
    was, before = now, was
    return before == "T" and now != "T"


was = None


def gate():
    return json.load(urllib.request.urlopen(f"http://127.0.0.1:{w.gate_admin}/status", timeout=5))


def at_work():
    """-> what is NOT as it was on A before the move"""
    time.sleep(1)
    pid = int((w.a.home / "run/worker.pid").read_text())
    state = pathlib.Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()[0] if alive(pid) else "none"
    g = gate()
    wrong = {"worker": state if state in ("T", "none") else None, "holding": g["holding"], "address": g["target"] != w.a.app,
             "read-only": w.a.psql("show default_transaction_read_only") != "off", "schedules": len(w.a.crontab.read_text().splitlines()) != 3}
    return {k: v for k, v in wrong.items() if v}


def empty_b():
    w.b.stop_all(); time.sleep(0.5)
    shutil.rmtree(w.b.home / "pg"); shutil.copytree(LAB / "template/pg-empty", w.b.home / "pg", copy_function=shutil.copy); os.chmod(w.b.home / "pg", 0o700)
    [f.unlink() for f in (w.b.home / "redis").iterdir()]
    shutil.rmtree(w.b.uploads, ignore_errors=True); w.b.envfile.unlink(missing_ok=True)
    w.b.start_stores()


def signalled(sig, when, delay=0.5, look=0.05):
    """The mover as its own process, hit by a signal as soon as when() is true."""
    p = subprocess.Popen([sys.executable, ROOT / "move/mover.py", str(w.n)], stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    while p.poll() is None and not when():
        time.sleep(look)
    time.sleep(delay)
    p.send_signal(sig)
    text = p.communicate(timeout=60)[0]
    try:
        return json.loads(text)
    except ValueError:
        return {"moved": None, "why": text[-300:]}


out, good = {}, True
try:
    (w.dir / "world.json").write_text(json.dumps(facts(w)))
    spawn([sys.executable, ROOT / "bench/load.py", w.n, 6, 0.5], w.dir / "load.log", w.dir / "load.pid")
    time.sleep(4)
    for name, go in (("redis fails", lambda: RedisFails(w).run()),
                     ("ctrl-c in the pause", lambda: signalled(signal.SIGINT, lambda: gate()["holding"])),
                     ("kill in the rehearsal", lambda: signalled(signal.SIGTERM, lambda: w.b.envfile.exists())),
                     ("kill while the worker dies", lambda: signalled(signal.SIGTERM, dying, 0, 0))):
        r = go()
        out[name] = {"moved": r["moved"], "why": r["why"], "way back failed at": r.get("way back failed at"), "not back at work": at_work()}
        good &= r["moved"] is False and not r["way back failed at"] and not out[name]["not back at work"]
        print(name, out[name], flush=True)
        empty_b()
    s = socket.create_connection(("127.0.0.1", w.gate))
    s.sendall(b"POST /noo/upload HTTP/1.1\r\nhost: x\r\ncontent-type: multipart/form-data; boundary=x\r\ncontent-length: 100000\r\n\r\n--x\r\n")
    time.sleep(0.5); s.close()
    cookie = next(e["cookie"] for e in map(json.loads, open(w.ledger)) if e["kind"] == "sign-in" and e["ok"])
    tab, body = socket.create_connection(("127.0.0.1", w.gate), timeout=10), json.dumps({"query": "subscription{allUpdates{__typename}}"})
    tab.sendall(f"POST /noo/graphql HTTP/1.1\r\nhost: x\r\naccept: text/event-stream\r\ncookie: {cookie}\r\ncontent-type: application/json\r\ncontent-length: {len(body)}\r\n\r\n{body}".encode())
    time.sleep(2)
    out["open tabs before the last move"] = gate()["streams"]
    last = mover.Move(w).run()
    time.sleep(3); stop(w.dir / "load.pid", wait=60); time.sleep(10)
    c = subprocess.run([sys.executable, ROOT / "check/check.py", w.dir / "world.json"], capture_output=True, text=True)
    out["open tabs after it"] = gate()["streams"]
    out["last move, after an upload broke off"] = last
    out["check"] = json.loads(c.stdout) if c.returncode in (0, 1) else c.stderr
    out["killed by the kernel meanwhile"] = memory()[1] - killed
    good = good and out["open tabs before the last move"] == 1 and out["open tabs after it"] == 0 and last["moved"] and c.returncode == 0 and not out["killed by the kernel meanwhile"]
    pathlib.Path(sys.argv[2]).write_text(json.dumps(out, indent=1, ensure_ascii=False))
    print("OK" if good else "WRONG", "| last move:", last["moved"], last.get("why", ""), "pause", last["pause"], "| check:", out["check"]["trouble"] if c.returncode in (0, 1) else out["check"])
    sys.exit(0 if good else 1)
finally:
    w.destroy()
