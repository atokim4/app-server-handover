#!/usr/bin/env python3
"""What does this app depend on? Read-only answer from the repo AND the running server.

  inventory.py --repo DIR --env FILE [--home DIR] [--crontab CMD] [--expected-db DSN] [--json]

--repo         checkout of the server code            --env          the env file the live app runs with
--home         folder(s) outside the repo to look at  --crontab      command that prints the schedule (default: crontab -l)
--expected-db  a scratch database built from the repo's migrations alone, to compare the live one with
Reads files, /proc, `SELECT`s in read-only transactions, and Redis commands that change nothing.
Values of settings are never printed, only names and whether they are set.
"""
import argparse, collections, json, os, pathlib, re, shlex, subprocess, sys, time

# package or setting name -> (service, what has to be in the owner's hands)
SERVICES = [
    ("Amazon S3", r"^AWS_|^S3_", ["aws-sdk", "@aws-sdk/client-s3"], "AWS account, bucket, access key"),
    ("Stripe", r"^STRIPE_", ["stripe"], "Stripe account, live keys, webhook signing secret"),
    ("SendGrid", r"^SENDGRID_", ["@sendgrid/mail"], "SendGrid account, sender domain, inbound parse setting"),
    ("Sendwithus", r"^SENDWITHUS_", ["sendwithus"], "Sendwithus account and its mail templates"),
    ("OneSignal (push)", r"^ONESIGNAL_", ["@onesignal/node-onesignal"], "OneSignal app, Apple push key, Firebase project"),
    ("Firebase", r"^FIREBASE_|^FCM_", ["firebase-admin"], "Firebase project"),
    ("Mapbox", r"^MAPBOX_", ["@mapbox/mapbox-sdk"], "Mapbox account and token"),
    ("Google sign-in", r"GOOGLE_(CLIENT|OAUTH)", ["passport-google-oauth", "google-auth-library"], "Google Cloud project with the OAuth client"),
    ("Apple sign-in", r"^APPLE_", ["apple-signin-auth"], "Apple developer account, service id and key"),
    ("Facebook sign-in", r"^FACEBOOK_", ["passport-facebook"], "Meta developer app"),
    ("LinkedIn sign-in", r"^LINKEDIN_", ["passport-linkedin-oauth2"], "LinkedIn developer app"),
    ("Slack", r"^SLACK_", ["@slack/web-api"], "Slack app; hook addresses may also sit in the database"),
    ("Sentry", r"^SENTRY_", ["@sentry/node"], "Sentry project"),
    ("Mixpanel", r"^MIXPANEL_", ["mixpanel"], "Mixpanel project"),
    ("Segment", r"^SEGMENT_", ["analytics-node", "@segment/analytics-node"], "Segment workspace"),
    ("Intercom", r"^INTERCOM_", ["intercom-client"], "Intercom workspace"),
    ("Twilio", r"^TWILIO_", ["twilio"], "Twilio account and number"),
    ("Unsplash", r"^UNSPLASH_", [], "Unsplash developer app"), ("Pexels", r"^PEXELS_", [], "Pexels key"),
    ("OpenAI", r"^OPENAI_", ["openai"], "OpenAI account and key"),
    ("Google Play / App Store links", r"(ANDROID|IOS)_APP_STORE_URL", [], "Play Console and App Store Connect accounts"),
]
SKIP = {"node_modules", ".git", "test", "tests", "__tests__", "dist", "build", "coverage"}
PLACEHOLDER = re.compile(r"^(x{2,}|your[-_ ]?.*|change[-_ ]?me|todo|.*placeholder.*)$", re.I)
SOURCE = (".js", ".cjs", ".mjs", ".ts", ".tsx", ".jsx")

p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
p.add_argument("--repo", required=True, type=pathlib.Path); p.add_argument("--env", required=True, type=pathlib.Path)
p.add_argument("--home", action="append", default=[], type=pathlib.Path); p.add_argument("--crontab", default="crontab -l")
p.add_argument("--expected-db"); p.add_argument("--json", action="store_true")
o = p.parse_args()
repo = o.repo.resolve()
notes = []


def run(cmd, stdin=None, env=None):
    try:
        r = subprocess.run(cmd, input=stdin, capture_output=True, text=True, timeout=60, env={**os.environ, **(env or {})})
    except (OSError, subprocess.TimeoutExpired) as e:
        return None, str(e)
    return (r.stdout, "") if r.returncode == 0 else (None, hide(r.stderr.strip()[-300:]))


def parse_env(path):
    out = {}
    for line in path.read_text(errors="replace").splitlines():
        m = re.match(r"\s*(?:export\s+)?([A-Za-z_]\w*)\s*=\s*(.*?)\s*$", line)
        if m:
            out[m[1]] = m[2].strip("'\"")
    return out


live = parse_env(o.env)
secrets = sorted({v for v in live.values() if len(v) >= 8} | {m for v in live.values() for m in re.findall(r"://[^:/@]*:([^@/]+)@", v)}, key=len, reverse=True)


def hide(text):
    """Nothing that comes from the server is printed before the values of its settings and any URL password are cut out."""
    text = re.sub(r"(://[^:/@\s]*:)[^@/\s]+@", r"\1***@", text)
    for s in secrets:
        if not s.startswith(("/", "http")) and not re.fullmatch(r"[a-z]+|\d+", s):
            text = text.replace(s, "***")
    return text


# -- repo
def source_files():
    for d, dirs, files in os.walk(repo):
        dirs[:] = [x for x in dirs if x not in SKIP]
        for f in files:
            if f.endswith(SOURCE) and ".test." not in f and ".spec." not in f:
                yield pathlib.Path(d) / f


used = collections.defaultdict(set)
for f in source_files():
    text = f.read_text(errors="replace")
    where = str(f.relative_to(repo))
    for m in re.finditer(r"\b(?:process\.)?env(?:\.|\[['\"])([A-Z][A-Z0-9_]{2,})\b", text):
        used[m[1]].add(where)
    for m in re.finditer(r"\{([^{}]*)\}\s*=\s*process\.env\b", text):
        for n in re.findall(r"\b([A-Z][A-Z0-9_]{2,})\b", m[1]):
            used[n].add(where)
    if re.search(r"process\.env\[\w+\]", text):   # names in a list, read as process.env[name]
        for n in re.findall(r"['\"]([A-Z][A-Z0-9]*_[A-Z0-9_]+)['\"]", text):
            used[n].add(where)
examples = [f for f in repo.glob(".env*") if re.search(r"example|sample|template|dist", f.name)]
documented = {k: v for f in examples for k, v in parse_env(f).items()}
commented = {n for f in examples for n in re.findall(r"^\s*#\s*([A-Z][A-Z0-9_]{2,})=", f.read_text(), re.M)}
RUNTIME = {"NODE_ENV", "PORT", "HOME", "PATH", "NODE_OPTIONS", "DEBUG", "CI", "TZ", "USER", "SHELL", "PWD"}


def state(n):
    v = live.get(n)
    if v is None: return "absent on server"
    if v == "": return "empty"
    if PLACEHOLDER.match(v): return "placeholder"
    if v == documented.get(n): return "same as example"
    return "set"


settings = {
    "example files": [f.name for f in examples],
    "in code, not in the example, set on the server": sorted(n for n in used if n not in documented and state(n) == "set"),
    "in code, not in the example, not set": sorted(n for n in used if n not in documented and state(n) != "set" and n not in RUNTIME),
    "in code and example, missing on the server": sorted(n for n in used if n in documented and n not in live),
    "on the server, in neither code nor example": sorted(n for n in live if n not in used and n not in documented),
    "own value on the server": sorted(n for n in live if state(n) == "set" and n in documented),
    "secret still the public example value": sorted(n for n in live if state(n) == "same as example" and re.search(r"SECRET|KEY|TOKEN|SALT|PASSWORD", n)),
}
packages = {}
for f in [repo / "package.json"]:
    if f.exists():
        j = json.loads(f.read_text())
        packages = {**j.get("devDependencies", {}), **j.get("dependencies", {})}
        settings["node wanted"] = j.get("engines", {}).get("node")
services = []
for name, pattern, pkgs, own in SERVICES:
    names = sorted(n for n in set(used) | set(live) if re.search(pattern, n))
    have = [x for x in pkgs if x in packages]
    if names or have:
        states = {n: state(n) for n in names}
        services.append({"service": name, "looks used": any(s == "set" for s in states.values()), "owner must hold": own, "settings": states, "packages": have})

git = {}
out, err = run(["git", "-C", str(repo), "status", "--porcelain", "--", str(repo)])
git["changes on the server that were never committed"] = [l for l in (out or "").splitlines()][:40] if out is not None else err
out, _ = run(["git", "-C", str(repo), "log", "--oneline", "--branches", "--not", "--remotes", "-20"])
remotes, _ = run(["git", "-C", str(repo), "remote", "-v"])
git["commits that were never pushed"] = out.splitlines() if out is not None and remotes else "no remote configured here, can't tell"

# -- schedules and processes
schedules = {}
out, err = run(shlex.split(o.crontab))
schedules["crontab"] = [hide(l) for l in out.splitlines() if l.strip() and not l.startswith("#")] if out is not None else f"could not read: {err}"
schedules["files the schedule writes"] = []
for path in re.findall(r">+\s*(/[^\s;&|]+)", out or ""):
    f = pathlib.Path(path)
    if path != "/dev/null":
        schedules["files the schedule writes"].append(f"{path}: " + (f"{f.stat().st_size} bytes, last written {time.strftime('%Y-%m-%d %H:%M', time.localtime(f.stat().st_mtime))}" if f.exists() else "DOES NOT EXIST, so this has not run successfully"))
schedules["/etc/cron.d"] = []
for f in sorted(pathlib.Path("/etc/cron.d").glob("*")) if os.path.isdir("/etc/cron.d") else []:
    try:
        schedules["/etc/cron.d"] += [f"{f.name}: {hide(l)}" for l in f.read_text().splitlines() if re.match(r"[\d*@]", l)]
    except OSError:
        notes.append(f"{f} is not readable for this user")
out, _ = run(["systemctl", "list-timers", "--all", "--no-legend", "--plain"])
schedules["systemd timers"] = [l.split()[-2] for l in out.splitlines() if len(l.split()) > 2] if out else []
schedules["start commands in the repo"] = {f.name: f.read_text().strip().splitlines() for f in repo.glob("Procfile*")}

watch = [repo] + [h.resolve() for h in o.home]
listening = collections.defaultdict(list)
out, _ = run(["ss", "-ltnpH"])
for l in (out or "").splitlines():
    for pid in re.findall(r"pid=(\d+)", l):
        listening[int(pid)].append(l.split()[3])
processes, hidden, me = [], 0, {os.getpid()}
near_home = lambda s: any(re.search(re.escape(str(h.resolve())) + r"(?![\w-])", s) for h in o.home)
up = os.getpid()
while up > 1:   # this run and whatever started it
    up = int(pathlib.Path(f"/proc/{up}/stat").read_text().rsplit(")", 1)[1].split()[1])
    me.add(up)
for d in pathlib.Path("/proc").glob("[0-9]*"):
    pid = int(d.name)
    if pid in me:
        continue
    try:
        cmd = (d / "cmdline").read_bytes().replace(b"\0", b" ").decode(errors="replace").strip()
        cwd = os.readlink(d / "cwd")
        env = {k: v for k, _, v in (x.partition("=") for x in (d / "environ").read_bytes().decode(errors="replace").split("\0")) if k}
        parent = int((d / "stat").read_text().rsplit(")", 1)[1].split()[1])
        name = (d / "comm").read_text().strip()
    except PermissionError:
        hidden += 1; continue
    except OSError:
        continue
    near = lambda s: any(re.search(re.escape(str(x)) + r"(?![\w-])", s) for x in watch)
    if not (near(cwd) or near(cmd)) or name in ("sh", "bash", "ugrep"):
        continue
    # one server among several on the same machine: settings that point elsewhere mean another app
    in_home = any(pathlib.Path(cwd).is_relative_to(h.resolve()) for h in o.home)
    if o.home and not in_home and not near_home(cmd) and not any(near_home(v) for v in env.values()):
        continue
    item = {"pid": pid, "what": hide(cmd)[:160], "listens on": sorted(set(listening.get(pid, []))), "child of": parent}
    if env.get("DATABASE_URL") and "app" not in name:
        differ = sorted(n for n in live if n in env and env[n] != live[n])
        if differ:
            item["runs with other values than the env file"] = differ
    if "--require" in env.get("NODE_OPTIONS", ""):
        item["loads code from outside its start command"] = re.findall(r"--require[= ](\S+)", env["NODE_OPTIONS"])
    processes.append(item)
pids = {x["pid"] for x in processes}
processes = sorted((x for x in processes if x["child of"] not in pids), key=lambda x: x["pid"])
if hidden:
    notes.append(f"{hidden} processes of other users could not be looked at; run it as root for a full list")

# -- folders
folders = []
for n, v in live.items():
    for path in re.findall(r"(?:(?<=[=\s:])|^)(/[^\s:=,;]+)", v):
        q = pathlib.Path(path)
        if q.exists() and not re.match(r"\w+://", v):
            inside = q.resolve().is_relative_to(repo)
            files = [x for x in q.rglob("*") if x.is_file()] if q.is_dir() else [q]
            folders.append({"path": str(q), "named by": n, "files": len(files), "bytes": sum(f.stat().st_size for f in files), "in the repo": inside})
for h in o.home:
    for q in sorted(h.iterdir()):
        if not any(f["path"] == str(q) for f in folders) and q != o.env:
            try:
                files = [x for x in q.rglob("*") if x.is_file()] if q.is_dir() else [q]
                folders.append({"path": str(q), "named by": None, "files": len(files), "bytes": sum(f.stat().st_size for f in files), "in the repo": False})
            except OSError:
                folders.append({"path": str(q), "named by": None, "files": "not readable"})

# -- database
OBJECTS = {
    "tables and columns": "select c.oid::regclass||'.'||a.attname||' '||format_type(a.atttypid,a.atttypmod)||case when a.attnotnull then ' not null' else '' end||coalesce(' default '||pg_get_expr(d.adbin,d.adrelid),'') from pg_class c join pg_attribute a on a.attrelid=c.oid and a.attnum>0 and not a.attisdropped left join pg_attrdef d on d.adrelid=c.oid and d.adnum=a.attnum where c.relkind in ('r','p','v','m') and c.relnamespace='public'::regnamespace",
    "indexes": "select indexdef from pg_indexes where schemaname='public'",
    "constraints": "select conrelid::regclass||': '||conname||' '||pg_get_constraintdef(oid) from pg_constraint where connamespace='public'::regnamespace and conrelid<>0",
    "triggers": "select tgrelid::regclass||': '||pg_get_triggerdef(oid) from pg_trigger where not tgisinternal",
    "functions": "select p.oid::regprocedure||' '||md5(prosrc) from pg_proc p where pronamespace='public'::regnamespace and not exists (select 1 from pg_depend where objid=p.oid and deptype='e')",
    "views": "select c.oid::regclass||': '||md5(pg_get_viewdef(c.oid)) from pg_class c where relkind in ('v','m') and relnamespace='public'::regnamespace",
    "extensions": "select extname from pg_extension",
}


def ask(dsn, sql):
    """One read-only transaction. The address goes in through the environment, not the process list."""
    m = re.match(r"postgres(?:ql)?://(?:([^:@/]*)(?::([^@]*))?@)?([^:/?]*)(?::(\d+))?/([^?]*)", dsn)
    env = dict(zip(("PGUSER", "PGPASSWORD", "PGHOST", "PGPORT", "PGDATABASE"), (x or "" for x in m.groups())))
    env = {k: v for k, v in env.items() if v} | {"PGOPTIONS": "-c default_transaction_read_only=on -c statement_timeout=30000"}
    out, err = run(["psql", "-XAtq", "-F", "\t", "-v", "ON_ERROR_STOP=1"], sql, env)
    if out is None:
        raise RuntimeError(err)
    return [l for l in out.splitlines() if l]


database = {}
dsn = live.get("DATABASE_URL", "")
if dsn:
    try:
        one = lambda q: ask(dsn, q)[0]
        database = {
            "version": one("show server_version"), "size": one("select pg_size_pretty(pg_database_size(current_database()))"),
            "encoding and sort order": one("select pg_encoding_to_char(encoding)||' '||datcollate from pg_database where datname=current_database()"),
            "extensions": [l.replace("\t", " ") for l in ask(dsn, "select extname, extversion from pg_extension order by 1")],
            "app signs in as": one("select current_user||case when rolsuper then ' (superuser)' else '' end from pg_roles where rolname=current_user"),
            "roles that can sign in": ask(dsn, "select rolname from pg_roles where rolcanlogin order by 1"),
            "other databases on this server": ask(dsn, "select datname from pg_database where not datistemplate and datname not in (current_database(),'postgres')"),
            "settings stored on the database or a role": ask(dsn, "select coalesce(d.datname,'*')||' / '||coalesce(r.rolname,'*')||': '||array_to_string(setconfig,', ') from pg_db_role_setting s left join pg_database d on d.oid=setdatabase left join pg_roles r on r.oid=setrole"),
            "server settings from its own config files (a dump leaves them behind)": ask(dsn, "select name||' = '||setting from pg_settings where source='configuration file' and name !~ '^(port|listen_addresses|unix_socket|log_|lc_|data_directory)' order by 1"),
            "replication slots": ask(dsn, "select slot_name from pg_replication_slots"),
            "tables without a primary key": ask(dsn, "select c.oid::regclass from pg_class c where relkind='r' and relnamespace='public'::regnamespace and not exists (select 1 from pg_constraint where conrelid=c.oid and contype='p') and not exists (select 1 from pg_depend where objid=c.oid and deptype='e') order by 1::text"),
        }
        hooks = ask(dsn, "select table_name||'\t'||column_name from information_schema.columns where table_schema='public' and column_name ~ '(hook|callback|endpoint).*(url)?$' and data_type in ('text','character varying') order by 1")
        database["columns that hold addresses the app calls"] = []
        for h in hooks:
            t, c = h.split("\t")
            n = one(f'select count(*) from "{t}" where "{c}" like \'http%\'')
            if n != "0":
                database["columns that hold addresses the app calls"].append(f"{t}.{c}: {n} rows")
        ran = set(ask(dsn, "select name from knex_migrations")) if ask(dsn, "select to_regclass('knex_migrations')") else None
        if ran is not None and (repo / "migrations").is_dir():
            files = {f.name for f in (repo / "migrations").glob("*.js")}
            database["migrations"] = {"run": len(ran), "in the repo but never run here": sorted(files - ran), "run here but not in the repo": sorted(ran - files)}
        if o.expected_db:
            diff = {}
            for kind, q in OBJECTS.items():
                a, b = set(ask(dsn, q)), set(ask(o.expected_db, q))
                if a - b: diff.setdefault("only on the live server", {})[kind] = sorted(a - b)
                if b - a: diff.setdefault("only in the migrations", {})[kind] = sorted(b - a)
            database["live database against the repo's migrations"] = diff or "same"
        else:
            notes.append("No --expected-db given: things made by hand in the live database are NOT listed. Build a scratch database from the migrations and run again.")
    except RuntimeError as e:
        database["could not read"] = str(e)
else:
    notes.append("No DATABASE_URL in the env file; the database was not looked at")

# -- redis
redis = {}
url = live.get("REDIS_URL", "")
m = re.match(r"rediss?://(?:([^:@]*):([^@]*)@)?([^:/]+)(?::(\d+))?(?:/(\d+))?", url)
if m:
    base = ["redis-cli", "-h", m[3], "-p", m[4] or "6379", "-n", m[5] or "0"]
    env = {"REDISCLI_AUTH": m[2]} if m[2] else {}
    info, err = run(base + ["info"], env=env)
    if info is None or "redis_version" not in info:
        redis["could not read"] = err or (info or "")[:200]
    else:
        get = lambda k: (re.search(rf"^{k}:(.*?)\r?$", info, re.M) or [None, None])[1]
        redis = {"version": get("redis_version"), "memory": get("used_memory_human")}
        keys, _ = run(base + ["--scan"], env=env)
        redis["keys by prefix"] = dict(collections.Counter(k.split(":")[0] + ":" for k in (keys or "").splitlines()).most_common(12))
        save, _ = run(base + ["config", "get", "save"], env=env)
        aof = get("aof_enabled")
        saved = bool(save and len(save.split("\n")) > 1 and save.split("\n")[1].strip())
        redis["survives a restart"] = "yes" if saved or aof == "1" else "NO: neither snapshots nor append-only file; a reboot signs everyone out and drops waiting jobs"

# -- what the settings alone would get wrong
for f in {x for q in processes for x in q.get("loads code from outside its start command", [])}:
    try:
        text = pathlib.Path(f).read_text(errors="replace")
    except OSError:
        text = ""
    touched = [s for s in services if any(re.search(rf"['\"]{re.escape(k)}['\"]", text) for k in s["packages"])]
    for s in touched:
        s["looks used"] = f"maybe not: {f} is loaded into the app and changes this package, read it"
    notes.append(f"{f} is loaded into the running app from outside its start command. Read it: it can change anything.")
for h in database.get("columns that hold addresses the app calls", []):
    for s in services:
        if s["service"].split()[0].lower() in h:
            s["looks used"] = f"yes, through the database: {h}"

result = hide(json.dumps({"settings": settings, "outside services": services, "code": git, "schedules": schedules, "processes": processes,
                          "folders and files": folders, "database": database, "redis": redis, "what this run could not see": notes}, ensure_ascii=False, indent=1))
if o.json:
    print(result)
    sys.exit(0)


def show(x, depth=0):
    pad = "  " * depth
    if isinstance(x, dict):
        for k, v in x.items():
            if isinstance(v, (dict, list)) and v:
                print(f"{pad}- {k}:"); show(v, depth + 1)
            else:
                print(f"{pad}- {k}: {'none' if v in ([], {}, None) else 'yes' if v is True else 'no' if v is False else v}")
    else:
        for v in x:
            if isinstance(v, dict):
                show(dict([(" / ".join(str(y) for y in list(v.values())[:1]), {k: y for k, y in list(v.items())[1:] if y not in ([], None)})]), depth)
            else:
                print(f"{pad}- {v}")


for title, part in json.loads(result).items():
    print(f"\n## {title[0].upper()}{title[1:]}\n")
    show(part) if part else print("- none")
