"""Moves the app from server A to server B while people use it.

Before the pause: copy settings, uploads and a rehearsal of the database; let B's Redis follow A's; start the app on B.
Pause: hold new requests, let running ones finish, freeze A, final copy, compare, switch the address, release the requests.
Anything that goes wrong before the switch puts A back to work. After the switch B holds the truth and there is no way back by this tool.
"""
import base64, hashlib, hmac, json, os, pathlib, re, signal, subprocess, sys, time, urllib.parse, urllib.request

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "bench"))
from world import CODE, ENV, Side, World, alive, read_env, sh, stop  # the bench says how to reach the two servers

EXTENSION_OWNER = "postgres"


class Move:
    verify = True

    def __init__(self, world: World):
        self.w, self.a, self.b = world, world.a, world.b
        self.times, self.t0 = {}, time.time()
        self.switched = self.worker_ends = False
        self.undo = []   # what brings A back, newest last

    # -- helpers
    def step(self, name):
        t = time.time()
        getattr(self, name)()
        self.times[name] = round(time.time() - t, 3)

    def gate(self, path, method="POST"):
        req = urllib.request.Request(f"http://127.0.0.1:{self.w.gate_admin}/{path}", method=method)
        return json.load(urllib.request.urlopen(req, timeout=5))

    def cron(self, side: Side, text=None):
        return sh(side.home / "bin/crontab", *([] if text is None else ["-"]), input=text)

    def copy_database(self, into):
        """dump | restore in one pipe; stops at the first error."""
        dump = subprocess.Popen(["pg_dump", "-Fc", "-Z0", self.a.dsn.replace("hylo_app:bench-only", "postgres")], env=ENV, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        restore = subprocess.run(["pg_restore", "--exit-on-error", "-d", self.b.admin_dsn.rsplit("/", 1)[0] + "/" + into], env=ENV, stdin=dump.stdout, capture_output=True, text=True)
        dump.stdout.close()
        err = dump.stderr.read().decode()
        if dump.wait() or restore.returncode:
            raise RuntimeError(f"database copy failed: {err[-400:]} {restore.stderr[-400:]}")

    def new_database(self, name):
        """Same encoding, sort order and stored settings as on A; what A's config file said about time zone and the like is kept too."""
        enc, coll, ctype = self.a.psql("select pg_encoding_to_char(encoding), datcollate, datctype from pg_database where datname='hylo'", admin=True).split("\t")
        self.b.psql(f"create database {name} owner hylo_app template template0 encoding '{enc}' lc_collate '{coll}' lc_ctype '{ctype}'", admin=True)
        for k in ("TimeZone", "DateStyle", "default_text_search_config"):
            v = self.a.psql(f"show {k}")
            if self.b.psql(f"show {k}", admin=True) != v:
                self.b.psql(f"alter database {name} set {k} to {v if k == 'DateStyle' else chr(39) + v + chr(39)}", admin=True)
        # settings stored on the database, or on a role inside it; the read-only one is this tool's own freeze
        for line in self.a.psql("select format(case when r.rolname is null then 'alter database %1$I set %3$I to %4$L' else 'alter role %2$I in database %1$I set %3$I to %4$L' end, "
                                f"'{name}', r.rolname, split_part(c,'=',1), substr(c, strpos(c,'=')+1)) from pg_db_role_setting s left join pg_roles r on r.oid=s.setrole, unnest(s.setconfig) c "
                                "where s.setdatabase=(select oid from pg_database where datname='hylo') and c not like 'default_transaction_read_only=%'", admin=True).splitlines():
            self.b.psql(line, admin=True)

    # -- before the pause
    def preflight(self):
        va, vb = (s.psql("show server_version_num", admin=True) for s in (self.a, self.b))
        if int(vb) // 10000 < int(va) // 10000:
            raise RuntimeError(f"Postgres on B ({vb}) is older than on A ({va})")
        have = set(self.b.psql("select name from pg_available_extensions", admin=True).split("\n"))
        need = set(self.a.psql("select extname from pg_extension").split("\n"))
        if need - have:
            raise RuntimeError(f"B's Postgres lacks extensions: {', '.join(sorted(need - have))}")
        if self.b.psql("select count(*) from pg_database where datname='hylo'", admin=True) != "0":
            raise RuntimeError("B already has a database called hylo; refusing to overwrite it")
        if self.b.uploads.is_dir() and any(self.b.uploads.iterdir()):
            raise RuntimeError("B's uploads folder isn't empty; refusing to mix files")
        if sh("redis-cli", "-p", self.b.redis, "dbsize").strip() != "0":
            raise RuntimeError("B's Redis isn't empty; refusing to overwrite it")

    def settings(self):
        """Same env file except for the addresses. Paths under A's home become paths under B's."""
        text = self.a.envfile.read_text().replace(str(self.a.home), str(self.b.home))
        for k, v in {"PORT": self.b.app, "DATABASE_URL": self.b.dsn, "REDIS_URL": self.b.redis_url}.items():
            text = re.sub(rf"^{k}=.*$", lambda m: f"{k}={v}", text, flags=re.M)
        self.b.envfile.touch(mode=0o600)
        self.b.envfile.write_text(text)
        # files the env file points at, such as a --require'd script outside the repo
        for f in re.findall(re.escape(str(self.a.home)) + r"[^\s,;:\"']*", self.a.envfile.read_text()):
            f = pathlib.Path(f)
            if f.is_file():
                (self.b.home / f.relative_to(self.a.home)).write_bytes(f.read_bytes())

    def roles(self):
        sql = sh("pg_dumpall", "--roles-only", "-d", self.a.admin_dsn)
        sql = "\n".join(l for l in sql.splitlines() if not re.match(rf"(CREATE|ALTER) ROLE {EXTENSION_OWNER}\b", l) and not l.startswith("\\"))
        self.b.psql(sql, admin=True)

    def uploads(self):
        self.b.uploads.mkdir(exist_ok=True)
        # --checksum: size and time are not proof. --delete: what was deleted on A since the first copy must not come back;
        # safe because preflight saw that B's folder was empty, so everything in it came from here
        # --copy-unsafe-links: a folder that is only a link to another disk of A must arrive as files, not as a link to nowhere
        sh("rsync", "-a", "--checksum", "--delete", "--copy-unsafe-links", f"{self.a.uploads}/", f"{self.b.uploads}/")

    def rehearse(self):
        self.new_database("hylo")
        self.copy_database("hylo")

    def follow_redis(self):
        self.undo.append(lambda: sh("redis-cli", "-p", self.b.redis, "replicaof", "no", "one"))
        sh("redis-cli", "-p", self.b.redis, "replicaof", "127.0.0.1", self.a.redis)
        for _ in range(200):
            info = sh("redis-cli", "-p", self.b.redis, "info", "replication")
            if "master_link_status:up" in info and "master_sync_in_progress:0" in info:
                return
            time.sleep(0.05)
        raise RuntimeError("B's Redis did not catch up with A's")

    def start_app_on_b(self):
        self.undo.append(lambda: stop(self.b.home / "run/app.pid"))
        self.b.start_app()

    def stop_background(self):
        """Schedules and the worker stop first; people keep using the app, their jobs wait in Redis and move along."""
        saved = self.cron(self.a)
        self.saved_cron = saved
        self.undo.append(lambda: self.cron(self.a, saved))
        self.cron(self.a, "")
        self.undo.append(self.worker_back)
        self.stop_worker_between_jobs()

    def worker_back(self):
        """An interruption can land anywhere in the stopping: on a frozen worker, or on one that is dying and still looks alive."""
        pidfile = self.a.home / "run/worker.pid"
        if self.worker_ends:   # it held no job, so ending it for good is safe
            stop(pidfile, signal.SIGKILL)
        elif pidfile.exists() and alive(int(pidfile.read_text())):
            os.kill(int(pidfile.read_text()), signal.SIGCONT)
        self.a.start_worker()

    def stop_worker_between_jobs(self, limit=20):
        """A plain SIGTERM leaves the jobs it was working on marked "active", and kue never runs those again. Running them
        once more could send a message twice. So: freeze the process, look whether it holds a job, let it go on if it does."""
        pidfile = self.a.home / "run/worker.pid"
        pid, end = int(pidfile.read_text()), time.time() + limit
        ns = read_env(self.a.envfile).get("KUE_NAMESPACE") or "q"
        self.worker_looks = 0
        while True:
            self.worker_looks += 1
            busy = True
            try:
                os.kill(pid, signal.SIGSTOP)
                time.sleep(0.03)   # commands already on their way reach Redis
                busy = self.jobs_in_hand(ns)
            finally:   # also when the look itself fails: a frozen worker would count as "still there" and never work again
                if busy:
                    os.kill(pid, signal.SIGCONT)
            if not busy:
                break
            if time.time() > end:
                # it is running again and stays; the way back must not start a second one next to it
                raise RuntimeError(f"the worker on A was never without a job in {limit} s")
            time.sleep(0.05)
        self.worker_ends = True
        stop(pidfile, signal.SIGKILL)
        time.sleep(0.1)
        others = [l for l in sh("redis-cli", "-p", self.a.redis, "client", "list").splitlines() if "cmd=blpop" in l]
        if others:
            raise RuntimeError(f"another worker is still waiting for jobs on A ({len(others)} connections); find and stop it first")
        # kue hands out jobs through a list of tokens; the frozen worker may have taken some without a job. Spare tokens do no harm.
        for kind in sh("redis-cli", "-p", self.a.redis, "smembers", f"{ns}:job:types").split():
            sh("redis-cli", "-p", self.a.redis, "lpush", f"{ns}:{kind}:jobs", *["1"] * 20)

    def jobs_in_hand(self, ns):
        """Jobs marked active, plus those taken off their own waiting list and not marked yet."""
        return int(sh("redis-cli", "-p", self.a.redis, "eval", """
          local taken = redis.call('zcard', KEYS[1]..':jobs:inactive')
          for _, t in ipairs(redis.call('smembers', KEYS[1]..':job:types')) do taken = taken - redis.call('zcard', KEYS[1]..':jobs:'..t..':inactive') end
          return redis.call('zcard', KEYS[1]..':jobs:active') + math.abs(taken)""", 1, ns))

    # -- the pause
    def hold(self):
        self.paused_at = time.time()
        self.undo.append(lambda: (self.gate(f"target?port={self.a.app}"), self.gate("open")))
        self.gate("hold")
        end = time.time() + 20
        while self.gate("status", "GET")["inFlight"]:
            if time.time() > end:
                raise RuntimeError("requests on A did not finish within 20 s")
            time.sleep(0.02)

    def freeze_a(self):
        """The app may still finish work after it answered: wait until its database and Redis stand still, then refuse writes."""
        def pulse():
            busy = self.a.psql("select count(*) from pg_stat_activity where datname='hylo' and state<>'idle' and pid<>pg_backend_pid()", admin=True)
            wrote = self.a.psql("select pg_current_wal_insert_lsn()", admin=True)
            jobs = sh("redis-cli", "-p", self.a.redis, "info", "replication")
            return busy, wrote, re.search(r"master_repl_offset:(\d+)", jobs)[1]
        last, still, end = None, 0, time.time() + 15
        while still < 4:
            now = pulse()
            still = still + 1 if now == last and now[0] == "0" else 0
            last = now
            if time.time() > end:
                raise RuntimeError("server A did not come to rest within 15 s")
            time.sleep(0.05)
        self.undo.append(lambda: self.a.psql("alter database hylo reset default_transaction_read_only; "
                                             "select pg_terminate_backend(pid) from pg_stat_activity where datname='hylo'", admin=True))
        self.a.psql("alter database hylo set default_transaction_read_only = on; "
                    "select pg_terminate_backend(pid) from pg_stat_activity where datname='hylo'", admin=True)

    def final_database(self):
        self.new_database("hylo_next")
        self.copy_database("hylo_next")

    def final_uploads(self):
        self.uploads()

    def promote_redis(self):
        want = re.search(r"master_repl_offset:(\d+)", sh("redis-cli", "-p", self.a.redis, "info", "replication"))[1]
        end = time.time() + 10
        while int(re.search(r"slave_repl_offset:(\d+)", sh("redis-cli", "-p", self.b.redis, "info", "replication"))[1]) < int(want):
            if time.time() > end:
                raise RuntimeError("B's Redis is behind A's")
            time.sleep(0.02)
        sh("redis-cli", "-p", self.b.redis, "replicaof", "no", "one")

    def swap_database(self):
        self.b.psql("alter database hylo allow_connections false; select pg_terminate_backend(pid) from pg_stat_activity where datname='hylo'", admin=True)
        self.b.psql("drop database hylo with (force)", admin=True)
        self.b.psql("alter database hylo_next rename to hylo", admin=True)

    def compare(self):
        """The mover's own look before it switches; bench/check is a separate program."""
        count = ("select string_agg(format('select %L, count(*) from %I.%I', schemaname||'.'||tablename, schemaname, tablename), ' union all ' order by tablename) "
                 "from pg_tables where schemaname not in ('pg_catalog','information_schema') and tablename <> 'spatial_ref_sys'")
        seqs = "select sequencename, last_value from pg_sequences where schemaname='public' order by 1"
        def look(side):
            return sorted(side.psql(side.psql(count)).split("\n")), side.psql(seqs)
        (ra, sa), (rb, sb) = look(self.a), look(self.b)
        if ra != rb:
            raise RuntimeError(f"row counts differ: {sorted(set(ra) ^ set(rb))[:6]}")
        if sa != sb:
            raise RuntimeError(f"sequences differ: {sorted(set(sa.splitlines()) ^ set(sb.splitlines()))[:6]}")
        names = [{os.path.relpath(os.path.join(d, f), s.uploads) for d, _, fs in os.walk(s.uploads, followlinks=True) for f in fs} for s in (self.a, self.b)]
        if names[0] - names[1]:
            raise RuntimeError(f"{len(names[0] - names[1])} uploaded files are missing on B")
        self.session_probe()

    def session_probe(self):
        """Take a signed-in session that exists on A and ask B who it is."""
        env = read_env(self.a.envfile)
        keys = [k for k in sh("redis-cli", "-p", self.a.redis, "--scan", "--pattern", "sess:*").split("\n") if re.match(r"sess:\d+:", k)]
        if not keys:
            return
        sid = keys[0][5:]
        sig = base64.b64encode(hmac.new(env["COOKIE_SECRET"].encode(), sid.encode(), hashlib.sha256).digest()).decode().rstrip("=")
        cookie = env["COOKIE_NAME"] + "=" + urllib.parse.quote(f"s:{sid}.{sig}", safe="")
        req = urllib.request.Request(f"http://127.0.0.1:{self.b.app}/noo/graphql", b'{"query":"{me{id}}"}', {"content-type": "application/json", "cookie": cookie})
        me = json.load(urllib.request.urlopen(req, timeout=10)).get("data", {}).get("me")
        if not me or me["id"] != sid.split(":")[0]:
            raise RuntimeError("B does not accept a session that was signed in on A")

    def switch(self):
        self.gate(f"target?port={self.b.app}")
        self.switched = True
        self.switched_at = time.time()
        self.gate("open")
        self.pause = round(time.time() - self.paused_at, 3)

    # -- after the switch
    def start_background(self):
        self.b.start_worker()
        self.cron(self.b, self.saved_cron.replace(str(self.a.home), str(self.b.home)).replace(self.a.dsn, self.b.dsn))

    def retire_a(self):
        """A keeps its data, read-only; its app is stopped so that nothing can reach it by accident."""
        stop(self.a.home / "run/app.pid", wait=10)

    BEFORE = ["preflight", "settings", "roles", "uploads", "rehearse", "follow_redis", "start_app_on_b", "stop_background"]
    PAUSE = ["hold", "freeze_a", "final_database", "final_uploads", "promote_redis", "swap_database", "compare", "switch"]
    AFTER = ["start_background", "retire_a"]

    def deaf(self):
        """From here on Ctrl-C and kill are not listened to: half a switch or half a way back is worse than a few seconds more."""
        for s in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
            signal.signal(s, signal.SIG_IGN)

    def run(self):
        def interrupted(number, frame):
            self.deaf()
            raise RuntimeError(f"interrupted by {signal.Signals(number).name}")
        before = {s: signal.signal(s, interrupted) for s in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP)}
        try:
            return self.move()
        finally:
            for s, was in before.items():
                signal.signal(s, was)

    def move(self):
        try:
            for name in self.BEFORE + self.PAUSE:
                if name == "compare" and not self.verify:
                    continue
                if name == "switch":
                    self.deaf()
                self.step(name)
        except Exception as e:
            self.deaf()
            if self.switched:
                raise
            # every step back is tried, even when one of them fails: A must come back as far as it can
            failed = []
            for back in reversed(self.undo):
                try:
                    back()
                except Exception as x:
                    failed.append(str(x))
            paused = getattr(self, "paused_at", None)
            return {"moved": False, "why": str(e), "way back failed at": failed, "pause": paused and round(time.time() - paused, 3), "steps": self.times}
        for name in self.AFTER:
            self.step(name)
        return {"moved": True, "pause": self.pause, "paused_at": self.paused_at, "switched_at": self.switched_at, "worker_looks": getattr(self, "worker_looks", 0), "steps": self.times}


if __name__ == "__main__":
    result = Move(World(int(sys.argv[1]))).run()
    print(json.dumps(result, indent=1))
    sys.exit(0 if result["moved"] else 1)
