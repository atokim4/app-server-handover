"""The bench: "worlds" with a server A, an empty server B, one public address in front and a listener for outgoing messages.

Everything is a plain process on 127.0.0.1. A world can be thrown away; the template it is copied from cannot be changed by it.
"""
import json, os, pathlib, re, secrets, shutil, signal, subprocess, sys, time, urllib.request

ROOT = pathlib.Path(__file__).resolve().parent.parent
LAB = pathlib.Path(os.environ.get("LAB", ROOT.parent / "lab"))
CODE = LAB / "hylo/apps/backend"
WORLDS = LAB / "worlds"
PATH = f"{LAB}/node24/bin:{LAB}/env/bin:/usr/bin:/bin"
ENV = {"PATH": PATH, "HOME": str(LAB), "LANG": "C.UTF-8", "LC_ALL": "C.UTF-8"}
PASSWORD = "hylo"


def last_in_line():
    """If memory runs out, the kernel should end the bench and not something that matters on this machine."""
    pathlib.Path("/proc/self/oom_score_adj").write_text("1000")


def memory():
    """-> (bytes still free under the limit that applies to us, processes the kernel has killed for memory so far)"""
    info = dict(re.findall(r"(\w+):\s+(\d+) kB", pathlib.Path("/proc/meminfo").read_text()))
    free = int(info["MemAvailable"]) * 1024
    killed = int(re.search(r"oom_kill (\d+)", pathlib.Path("/proc/vmstat").read_text())[1])
    group = pathlib.Path("/sys/fs/cgroup") / pathlib.Path("/proc/self/cgroup").read_text().split("::", 1)[-1].strip().lstrip("/")
    try:
        limit = (group / "memory.max").read_text().strip()
        if limit != "max":
            reclaimable = sum(int(x) for x in re.findall(r"^(?:active_file|inactive_file|slab_reclaimable) (\d+)", (group / "memory.stat").read_text(), re.M))
            free = min(free, int(limit) - int((group / "memory.current").read_text()) + reclaimable)
    except OSError:
        pass
    return free, killed


def sh(*cmd, env=None, input=None, check=True, cwd=None):
    r = subprocess.run([str(c) for c in cmd], env={**ENV, **(env or {})}, input=input, text=True, capture_output=True, cwd=cwd)
    if check and r.returncode:
        raise RuntimeError(f"{cmd[0]} failed ({r.returncode}): {(r.stderr or r.stdout)[-600:]}")
    return r.stdout


def spawn(cmd, log, pidfile, env=None, cwd=None):
    p = subprocess.Popen([str(c) for c in cmd], env={**ENV, **(env or {})}, cwd=cwd, stdout=open(log, "a"),
                         stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL, start_new_session=True, preexec_fn=last_in_line)
    pathlib.Path(pidfile).write_text(str(p.pid))
    return p


def alive(pid):
    try:
        return pathlib.Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()[0] != "Z"
    except OSError:
        return False


def stop(pidfile, sig=signal.SIGTERM, wait=12):
    """Stops a process; returns seconds waited, or None when it wasn't running."""
    f = pathlib.Path(pidfile)
    if not f.exists():
        return None
    pid = int(f.read_text())
    t = time.time()
    if alive(pid):
        os.kill(pid, sig)
        while alive(pid) and time.time() - t < wait:
            time.sleep(0.05)
        if alive(pid):
            os.kill(pid, signal.SIGKILL)
    f.unlink()
    return round(time.time() - t, 2)


def read_env(path):
    out = {}
    for line in pathlib.Path(path).read_text().splitlines():
        m = re.match(r"([A-Za-z_]\w*)=(.*)", line)
        if m:
            out[m[1]] = m[2]
    return out


class Side:
    """One server: a home folder with its env file, Postgres, Redis, uploads, crontab, logs."""

    def __init__(self, world, name, base):
        self.home, self.name = world / name, name
        self.app, self.pg, self.redis = base, base + 1, base + 2
        self.envfile, self.uploads = self.home / "server.env", self.home / "uploads"
        self.crontab = self.home / "crontab.txt"
        self.admin_dsn = f"postgres://postgres@127.0.0.1:{self.pg}/postgres"
        self.dsn = f"postgres://hylo_app:bench-only@127.0.0.1:{self.pg}/hylo"
        self.redis_url = f"redis://127.0.0.1:{self.redis}"

    def start_stores(self):
        sh("pg_ctl", "-D", self.home / "pg", "-o", f"-p {self.pg} -c listen_addresses=127.0.0.1 -k /tmp", "-l", self.home / "logs/pg.log", "-w", "start")
        sh("redis-server", "--port", self.redis, "--bind", "127.0.0.1", "--save", "", "--repl-diskless-sync-delay", "0", "--daemonize", "yes", "--dir", self.home / "redis")

    def stop_all(self):
        for p in ("app", "worker"):
            stop(self.home / f"run/{p}.pid", wait=3)
        sh("redis-cli", "-p", self.redis, "shutdown", "nosave", check=False)
        sh("pg_ctl", "-D", self.home / "pg", "-m", "immediate", "stop", check=False)

    def start_app(self, wait=True):
        spawn(["node", "app.js"], self.home / "logs/app.log", self.home / "run/app.pid", read_env(self.envfile), CODE)
        if wait:
            self.wait_app()

    def wait_app(self, limit=90):
        t = time.time()
        while time.time() - t < limit:
            try:
                req = urllib.request.Request(f"http://127.0.0.1:{self.app}/noo/graphql", b'{"query":"{__typename}"}', {"content-type": "application/json"})
                if b"Query" in urllib.request.urlopen(req, timeout=3).read():
                    return round(time.time() - t, 2)
            except OSError:
                time.sleep(0.2)
        raise RuntimeError(f"app on {self.name} did not answer in {limit} s, see {self.home}/logs/app.log")

    def start_worker(self):
        """Never a second one: a worker that is still there stays the only one."""
        f = self.home / "run/worker.pid"
        if f.exists() and alive(int(f.read_text())):
            return
        spawn(["node", "worker.js"], self.home / "logs/worker.log", self.home / "run/worker.pid", read_env(self.envfile), CODE)

    def psql(self, sql, admin=False, db=None):
        dsn = self.admin_dsn if admin else self.dsn
        if db:
            dsn = dsn.rsplit("/", 1)[0] + "/" + db
        return sh("psql", dsn, "-XAtq", "-v", "ON_ERROR_STOP=1", "-F", "\t", input=sql).strip()


def facts(w):
    """What the checker is told: where things are and how A was set up. Nothing about how the move went."""
    side = lambda s: {"admin": s.admin_dsn.rsplit("/", 1)[0] + "/hylo", "redis": s.redis, "uploads": str(s.uploads), "crontab": str(s.home / "bin/crontab"),
                      "home": str(s.home), "env": str(s.envfile)}
    return {"path": PATH, "url": w.url, "ledger": str(w.ledger), "sent": str(w.sent), "queue": "hylolive", "a": side(w.a), "b": side(w.b),
            "cron lines": len(w.a.crontab.read_text().splitlines())}


class World:
    def __init__(self, n):
        self.n, self.dir = n, WORLDS / f"w{n}"
        base = 21000 + n * 20
        self.a, self.b = Side(self.dir, "a", base), Side(self.dir, "b", base + 5)
        self.gate, self.gate_admin, self.sink = base + 10, base + 11, base + 12
        self.url = f"http://127.0.0.1:{self.gate}"
        self.ledger, self.sent = self.dir / "ledger.jsonl", self.dir / "sent.jsonl"

    def create(self):
        """Server A running as he left it, server B with an empty Postgres and Redis and nothing else."""
        self.destroy()
        t = LAB / "template"
        for s in (self.a, self.b):
            for d in ("redis", "logs", "run", "bin"):
                (s.home / d).mkdir(parents=True)
            shutil.copytree(t / ("pg" if s is self.a else "pg-empty"), s.home / "pg", copy_function=shutil.copy)
            os.chmod(s.home / "pg", 0o700)
            s.crontab.write_text("")
            (s.home / "bin/crontab").write_text(f'#!/bin/sh\n# stands in for the system crontab of this server\n[ "$1" = - ] && exec cat > "{s.crontab}"\nexec cat "{s.crontab}"\n')
            os.chmod(s.home / "bin/crontab", 0o755)
            s.start_stores()
        a = self.a
        shutil.copytree(t / "uploads", a.uploads)
        shutil.copy(ROOT / "bench/local-disk.js", a.home / "local-disk.js")
        env = dict(re.findall(r"^([A-Z_0-9]+)=(.*)$", (t / "server.env").read_text(), re.M))
        env.update(PORT=a.app, DATABASE_URL=a.dsn, REDIS_URL=a.redis_url, LOCAL_UPLOADS_DIR=a.uploads, DOMAIN=f"127.0.0.1:{self.gate}",
                   NODE_OPTIONS=f"--require={a.home}/local-disk.js --require={ROOT}/bench/no-outside.js")
        a.envfile.write_text("".join(f"{k}={v}\n" for k, v in env.items()))
        os.chmod(a.envfile, 0o600)
        a.crontab.write_text(f"*/10 * * * * cd {CODE} && env $(cat {a.envfile}) node cron.js --interval every10minutes\n"
                             f"0 * * * * cd {CODE} && env $(cat {a.envfile}) node cron.js --interval hourly\n"
                             f"15 3 * * * pg_dump {a.dsn} > {a.home}/last-backup.sql\n")
        self.sent.touch()
        a.psql(f"update groups set slack_hook_url='http://127.0.0.1:{self.sink}/hook'")
        spawn([sys.executable, ROOT / "bench/sink.py", self.sink, self.sent], self.dir / "sink.log", self.dir / "sink.pid")
        spawn(["node", ROOT / "move/gate.js", self.gate, self.gate_admin, a.app], self.dir / "gate.log", self.dir / "gate.pid")
        a.start_app()
        a.start_worker()
        return self

    def destroy(self):
        if self.dir.exists():
            for p in ("load", "gate", "sink"):
                stop(self.dir / f"{p}.pid", wait=2)
            for s in (self.a, self.b):
                s.stop_all()
            time.sleep(0.3)   # an immediate stop returns before the last child process has let go of its files
            shutil.rmtree(self.dir)


def template():
    """Builds lab/template once from the fetched, seeded database."""
    t = LAB / "template"
    shutil.rmtree(t, ignore_errors=True)
    (t / "uploads/evo-uploads/user/53/post/new").mkdir(parents=True)
    for i in range(40):
        (t / f"uploads/evo-uploads/user/53/post/new/old_{i}.txt").write_text(f"made-up file {i}\n" * (i * 50 + 1))
    sh("initdb", "-D", t / "pg-empty", "-U", "postgres", "-A", "trust")
    with open(t / "pg-empty/postgresql.conf", "a") as f:   # a new server is seldom set up like the old one
        f.write("timezone = 'UTC'\n")
    shutil.copytree(LAB / "data", t / "pg")
    os.chmod(t / "pg", 0o700)
    with open(t / "pg/postgresql.conf", "a") as f:
        f.write("timezone = 'Asia/Tashkent'\n")
    port = 20990
    sh("pg_ctl", "-D", t / "pg", "-o", f"-p {port} -c listen_addresses=127.0.0.1 -k /tmp", "-l", t / "pg.log", "-w", "start")
    try:
        dsn = f"postgres://postgres@127.0.0.1:{port}/hylo"
        (t / "from-migrations.sql").write_text(sh("pg_dump", "-s", "--no-owner", "--no-privileges", dsn))
        sh("psql", dsn, "-Xq", "-v", "ON_ERROR_STOP=1", "-f", ROOT / "bench/template.sql")
        if sh("psql", dsn, "-XAtc", "select count(*) from linked_account where provider_user_id is null").strip() != "0":
            raise RuntimeError("the seed's test account has no password; nobody could sign in")
    finally:
        sh("pg_ctl", "-D", t / "pg", "-m", "fast", "-w", "stop")
    env = dict(re.findall(r"^([A-Z_0-9]+)=(.*)$", (CODE / ".env.example").read_text(), re.M))
    for k in ("NODE_TLS_REJECT_UNAUTHORIZED", "APP_BASE", "PLAY_APP_SECRET"):
        env.pop(k, None)
    key = sh("sh", "-c", "openssl genrsa -traditional 2048 2>/dev/null | base64 | tr -d '\\n'")
    env.update(OIDC_KEYS=key, COOKIE_SECRET=secrets.token_hex(24), JWT_SECRET=secrets.token_hex(24), COOKIE_NAME="hylo-live",
               STRIPE_SECRET_KEY="sk_test_" + secrets.token_hex(12), DEBUG_SQL="", DEBUG_GRAPHQL="", GRAPHQL_YOGA_LOG_LEVEL="error",
               SAILS_LOG_LEVEL="debug", NODE_ENV="development", AWS_ACCESS_KEY_ID="unused-local-disk", AWS_SECRET_ACCESS_KEY="unused-local-disk",
               # on the live server and in the code, but not in .env.example
               KUE_NAMESPACE="hylolive", SEARCH_STATEMENT_TIMEOUT_MS="4000", HYLO_ADMINS="53,54", DISABLE_EMAIL_SENDING="true", DISABLE_SEGMENT="true")
    (t / "server.env").write_text("".join(f"{k}={v}\n" for k, v in env.items()))


if __name__ == "__main__":
    what = sys.argv[1]
    if what == "template":
        template()
    elif what == "up":
        w = World(int(sys.argv[2])).create()
        print(json.dumps({"public": w.url, "a": str(w.a.home), "b": str(w.b.home)}))
    elif what == "down":
        World(int(sys.argv[2])).destroy()
