"""Damage done to a server B after a clean move, one kind at a time on the same world: does the checker name each new one?
usage: after.py <world number> <result.json>      Found by two hostile readers whose lists the checker of that day passed without a word."""
import json, pathlib, re, subprocess, sys, time

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT / "bench"), str(ROOT / "move")]
from world import World, facts, last_in_line, memory, sh, spawn, stop
import mover

last_in_line()
end = time.time() + 180
while memory()[0] < 3 << 30 and time.time() < end:
    time.sleep(2)
killed = memory()[1]
w = World(int(sys.argv[1])).create()
KEYLESS = "from pg_class c where relkind='r' and relnamespace='public'::regnamespace and not exists (select 1 from pg_constraint where conrelid=c.oid and contype='p') and not exists (select 1 from pg_depend where objid=c.oid and deptype='e')"
gone = w.a.uploads / "evo-uploads/user/53/post/new/old_7.txt"


class Move(mover.Move):
    def step(self, name):   # somebody deletes a file on A between the first and the last copy of the uploads
        super().step(name)
        if name == "rehearse":
            gone.unlink()


def linked_folder():
    """One upload folder on A is only a link to a bigger disk, as people do when the first one is full."""
    disk = w.a.home / "bigdisk/54"
    disk.mkdir(parents=True)
    for i in range(5):
        (disk / f"photo_{i}.txt").write_text(f"photo {i}\n")
    (w.a.uploads / "evo-uploads/user/54").symlink_to(disk)


def check():
    c = subprocess.run([sys.executable, ROOT / "check/check.py", w.dir / "world.json"], capture_output=True, text=True)
    if c.returncode not in (0, 1):
        raise RuntimeError(c.stderr)
    return json.loads(c.stdout)["trouble"]


sql = lambda q: w.b.psql(q, admin=True, db="hylo")
def env(change): w.b.envfile.write_text(change(w.b.envfile.read_text()))
def put_back(): (w.b.uploads / gone.relative_to(w.a.uploads)).write_text("back from the dead")
DAMAGE = [   # ordered so that each new symptom can be told from those already there
    ("a deleted file is back", "upload-came-back", put_back),
    ("a hand-made table is empty", "row-missing", lambda: sql("truncate member_notes")),
    ("the phones' tokens are gone", "phone-signed-out", lambda: sql("delete from oidc_payloads where type in ('AccessToken', 'RefreshToken')")),
    ("tables without a primary key are empty", "row-missing", lambda: [sql(f"delete from {t}") for t in sql(f"select c.oid::regclass {KEYLESS}").split()]),
    ("the text of all old posts is gone", "row-changed", lambda: sql("update posts set description = null")),
    ("all old comments belong to one person", "row-changed", lambda: sql("update comments set user_id = (select min(id) from users)")),
    ("everybody is out of every group", "row-changed", lambda: sql("update group_memberships set active = false")),
    ("everybody joined five hours earlier", "row-changed", lambda: sql("update users set created_at = created_at - interval '5 hours'")),
    ("the settings of all groups are empty", "row-changed", lambda: sql("update groups set settings = '{}'")),
    ("old comments are there twice", "row-from-nowhere", lambda: sql("insert into comments (user_id, post_id, text, created_at, active) select user_id, post_id, text, created_at, active from comments where text !~ '[0-9a-f]{32}'")),
    ("everybody is signed out in ten minutes", "session-shortened", lambda: sh("redis-cli", "-p", w.b.redis, "eval", "for _,k in ipairs(redis.call('keys','sess:*')) do redis.call('expire',k,600) end", 0)),
    ("the triggers of a table are switched off", "object-missing", lambda: sql("alter table member_notes disable trigger all")),
    ("the id default of posts is gone", "object-missing", lambda: sql("alter table posts alter column id drop default")),
    ("the time limit stored for the app's role is gone", "database-behaves-differently", lambda: sql("alter role hylo_app in database hylo reset all")),
    ("a schedule on B is commented out", "schedule", lambda: w.b.crontab.write_text("# " + w.b.crontab.read_text())),
    ("schedules on B work in A's folder", "schedule", lambda: w.b.crontab.write_text(w.b.crontab.read_text().replace(str(w.b.home), str(w.a.home)))),
    ("three settings are missing", "setting-missing", lambda: env(lambda t: re.sub(r"^(HYLO_ADMINS|DISABLE_EMAIL_SENDING|KUE_NAMESPACE)=.*\n", "", t, flags=re.M))),
    ("the token secret is a new one", "secret-changed", lambda: env(lambda t: re.sub(r"^JWT_SECRET=.*$", "JWT_SECRET=new", t, flags=re.M))),
    ("B's worker has stopped", "no-worker", lambda: stop(w.b.home / "run/worker.pid")),
    ("a second worker is alive on A", "old-worker-alive", lambda: (w.a.start_worker(), time.sleep(9))),
]
try:
    (w.dir / "world.json").write_text(json.dumps(facts(w)))
    spawn([sys.executable, ROOT / "bench/load.py", w.n, 6, 0.5], w.dir / "load.log", w.dir / "load.pid")
    linked_folder()
    time.sleep(4)
    moved = Move(w).run()
    time.sleep(3)
    stop(w.dir / "load.pid", wait=60)
    time.sleep(9)
    (w.a.home / "bigdisk").rename(w.a.home / "switched-off")
    linked = len(list((w.b.uploads / "evo-uploads/user/54").glob("*.txt")))
    (w.a.home / "switched-off").rename(w.a.home / "bigdisk")
    out = {"files of the linked folder on B without A's disk, of 5": linked, "moved": moved["moved"], "why": moved.get("why"), "trouble before any damage": check(), "damage": []}
    seen = {k: v["n"] for k, v in out["trouble before any damage"].items()}
    for what, symptom, do in DAMAGE:
        do()
        now = {k: v["n"] for k, v in check().items()}
        new = {k: n - seen.get(k, 0) for k, n in now.items() if n > seen.get(k, 0)}   # a new symptom, or more of a known one
        out["damage"].append({"what": what, "expected": symptom, "new": new, "seen": symptom in new})
        seen = now
    out["killed by the kernel meanwhile"] = memory()[1] - killed
    pathlib.Path(sys.argv[2]).write_text(json.dumps(out, indent=1, ensure_ascii=False))
    print("moved", out["moved"], out["why"] or "", "| clean before:", out["trouble before any damage"] or "yes", "| killed:", out["killed by the kernel meanwhile"])
    print("files of the linked folder that B has by itself:", linked, "of 5")
    for d in out["damage"]:
        print("SEEN  " if d["seen"] else "MISSED", d["what"], "->", d["new"])
    sys.exit(0 if not out["trouble before any damage"] and all(d["seen"] for d in out["damage"]) and linked == 5 and not out["killed by the kernel meanwhile"] else 1)
finally:
    w.destroy()
