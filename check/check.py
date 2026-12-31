"""Did the move keep every promise? Shares no code with the mover and doesn't ask it anything.

Sources: the ledger of what people were told, what the outside listener received, and the two servers as they are.
usage: check.py <world.json> [--on a|b]     exit 0 = nothing wrong, 1 = trouble found, 2 = could not check
Output: {"trouble": {<symptom>: [examples]}, "counted": {...}}
"""
import collections, hashlib, json, os, pathlib, re, subprocess, sys, urllib.error, urllib.parse, urllib.request

def broken(kind, value, tb):
    """1 means "trouble found", so a crash of this program must never end with it."""
    sys.__excepthook__(kind, value, tb)
    sys.stderr.flush()
    os._exit(2)


sys.excepthook = broken
w = json.load(open(sys.argv[1]))
on = sys.argv[sys.argv.index("--on") + 1] if "--on" in sys.argv else "b"
here, other = w[on], w["a" if on == "b" else "b"]
trouble, counted = collections.defaultdict(list), {}


def run(*cmd, stdin=None):
    r = subprocess.run([str(c) for c in cmd], input=stdin, capture_output=True, text=True, env={"PATH": w["path"], "LC_ALL": "C.UTF-8"})
    if r.returncode:
        print(f"could not check: {cmd[0]}: {r.stderr[-400:]}", file=sys.stderr)
        sys.exit(2)
    return r.stdout


def rows(side, sql):
    return [l.split("\t") for l in run("psql", side["admin"], "-XAtq", "-F", "\t", "-v", "ON_ERROR_STOP=1", stdin=sql).splitlines() if l]


ledger = [json.loads(l) for l in open(w["ledger"])]
kept = collections.defaultdict(list)
for e in ledger:
    if e["ok"]:
        kept[e["kind"]].append(e)
refused = [e for e in ledger if not e["ok"]]
counted["accepted"] = {k: len(v) for k, v in kept.items()}
counted["refused"] = len(refused)
for e in refused:
    trouble["refused"].append(f"{e['kind']} at {e['t']:.2f}: {e['status']} {json.dumps(e['answer'])[:160]}")

# 1. every accepted write is there exactly once, under the id the person was given
for kind, table, col in (("post", "posts", "name"), ("comment", "comments", "text")):
    there = collections.defaultdict(list)
    for id_, text in rows(here, f"select id, regexp_replace({col}, '<[^>]*>|\\s', '', 'g') from {table}"):
        there[text].append(id_)
    for e in kept[kind]:
        found = there.get(e["mark"], [])
        if not found:
            trouble["lost-write"].append(f"{kind} {e['id']} ({e['mark'][:8]})")
        elif len(found) > 1:
            trouble["doubled-write"].append(f"{kind} {e['mark'][:8]} as {found}")
        elif found != [e["id"]]:
            trouble["changed-id"].append(f"{kind} {e['id']} is now {found[0]}")
reactions = collections.Counter((u, p, e) for u, p, e in rows(here, "select user_id, entity_id, emoji_full from reactions where entity_type='post'"))
for e in kept["react"]:
    n = reactions[(e["user"], e["post"], e["emoji"])]
    if n != 1:
        trouble["lost-write" if n == 0 else "doubled-write"].append(f"reaction {e['emoji']} by {e['user']} on {e['post']}: {n}")

# every row the old server held at the switch is on the new one, with the same words, yes/no values, JSON, creation date and owners.
# Other numbers and dates may move on when people use the app afterwards, so they are not compared. Neither are comments.recent
# and posts.reactions_summary: the app itself changes them when a new comment or reaction comes.
if on == "b":
    cols = collections.defaultdict(list)
    for table, key, col in rows(other, """select c.oid::regclass, k.expr, a.attname from pg_class c
        join pg_constraint p on p.conrelid=c.oid and p.contype='p'
        cross join lateral (select string_agg(format('%I::text', attname), '||''/''||' order by attnum) as expr from pg_attribute where attrelid=c.oid and attnum=any(p.conkey)) k
        left join pg_attribute a on a.attrelid=c.oid and a.attnum>0 and not a.attisdropped and (
          a.atttypid in ('text'::regtype,'varchar'::regtype,'bpchar'::regtype) or a.attname='created_at' or (a.atttypid in ('bool'::regtype,'json'::regtype,'jsonb'::regtype) and a.attname not in ('recent','reactions_summary'))
          or exists (select 1 from pg_constraint f where f.conrelid=c.oid and f.contype='f' and a.attnum=any(f.conkey)))
        where c.relkind='r' and c.relnamespace='public'::regnamespace and not exists (select 1 from pg_depend d where d.objid=c.oid and d.deptype='e') order by 1::text, a.attnum"""):
        cols[(table, key)] += [col] if col else []
    q = " union all ".join("select '%s', %s, md5(concat_ws('|', ''%s)) from %s" % (t, k, "".join(f", coalesce(\"{c}\"::text,'~')" for c in cs), t) for (t, k), cs in cols.items())
    exists = {r[0] for r in rows(here, "select c.oid::regclass from pg_class c where relkind='r' and relnamespace='public'::regnamespace")}
    old = {(t, i): h for t, i, h in rows(other, q)}
    q_here = " union all ".join(part for part, (t, k) in zip(q.split(" union all "), cols) if t in exists)
    new = {(t, i): h for t, i, h in rows(here, q_here)}
    counted["old rows compared"] = len(old)
    for (t, i), h in old.items():
        if (t, i) not in new:
            trouble["row-missing"].append(f"{t} {i}")
        elif new[(t, i)] != h:
            trouble["row-changed"].append(f"{t} {i}")
    # tables without a primary key can only be counted
    keyless = [r[0] for r in rows(other, "select c.oid::regclass from pg_class c where relkind='r' and relnamespace='public'::regnamespace and not exists (select 1 from pg_constraint where conrelid=c.oid and contype='p') and not exists (select 1 from pg_depend d where d.objid=c.oid and d.deptype='e')") if r[0] in exists]
    count = " union all ".join(f"select '{t}', count(*) from {t}" for t in keyless)
    if count:
        was, now = dict(rows(other, count)), dict(rows(here, count))
        for t in was:
            if int(now[t]) < int(was[t]):
                trouble["row-missing"].append(f"{t}: {was[t]} rows before, {now[t]} now")
    # and nothing is there that nobody wrote
    marks = {e["mark"] for e in ledger if e.get("mark")}
    for table, col in (("posts", "name"), ("comments", "text")):
        for i, text in rows(here, f"select id, regexp_replace(coalesce({col},''), '<[^>]*>|\\s', '', 'g')||'.' from {table}"):
            if (table, i) not in old and text[:-1] not in marks:
                trouble["row-from-nowhere"].append(f"{table} {i}")

# 2. everyone who was signed in still is
cookies = {e["cookie"]: e["user"] for e in kept["sign-in"]}
stored = set(run("redis-cli", "-p", here["redis"], "--scan", "--pattern", "sess:*").split("\n"))
for cookie, user in cookies.items():
    req = urllib.request.Request(w["url"] + "/noo/graphql", b'{"query":"{me{id}}"}', {"content-type": "application/json", "cookie": cookie})
    me = (json.load(urllib.request.urlopen(req, timeout=20)).get("data") or {}).get("me")
    if not me or me["id"] != user:
        sid = re.search(r"=s%3A(.*?)\.", cookie)[1].replace("%3A", ":")
        # two different causes look the same to the person: the session is gone, or it's there and its signature isn't accepted
        trouble["session-refused" if "sess:" + sid in stored else "session-gone"].append(f"user {user}")
counted["sessions"] = len(cookies)
# they also last as long as before: using the app only makes a session last longer, never shorter
if on == "b":
    TTLS = "local r={} for _,k in ipairs(redis.call('keys','sess:*')) do r[#r+1]=k..' '..redis.call('ttl',k) end return r"
    life = lambda side: dict(l.rsplit(" ", 1) for l in run("redis-cli", "-p", side["redis"], "eval", TTLS, 0).splitlines() if l)
    was, now = life(other), life(here)
    for k in was.keys() & now.keys():
        if int(now[k]) >= 0 and (int(was[k]) == -1 or int(now[k]) < int(was[k]) - 60):
            trouble["session-shortened"].append(f"{k.split(':')[1]}: {was[k]} s on the old server, {now[k]} s here")
# ... and so is every phone. It holds an access token and a refresh token that works once, so this program is one more opening of the
# app: it uses the newest pair and writes down what it got, for the next time it looks at the same world.
def ask(path, body=b"", **headers):
    try:
        return json.load(urllib.request.urlopen(urllib.request.Request(w["url"] + path, body, headers), timeout=20))
    except urllib.error.HTTPError as e:
        return {"answered": f"{e.code} {e.read()[:120].decode(errors='replace')}"}
phones, own = {}, w["ledger"] + ".phones"
for e in kept["phone"] + ([json.loads(l) for l in open(own)] if os.path.exists(own) else []):
    phones[e["phone"]] = e
for e in phones.values():
    session = ask("/noo/session/from-token", authorization="Bearer " + e["access"])
    pair = ask("/noo/oauth/token", urllib.parse.urlencode({"grant_type": "refresh_token", "client_id": "hylo-mobile", "refresh_token": e["refresh"]}).encode())
    if not session.get("success") or not pair.get("refresh_token"):
        trouble["phone-signed-out"].append(f"user {e['user']}: session {session.get('answered', 'ok')}, new tokens {pair.get('answered', 'ok')}")
    else:
        with open(own, "a") as f:
            f.write(json.dumps({"phone": e["phone"], "user": e["user"], "access": pair["access_token"], "refresh": pair["refresh_token"]}) + "\n")
counted["phones"] = len(phones)

# 3. new rows get free ids
# (a counter can belong to a column, or only be named in its default: this app has ten of the second kind, users and posts among them)
owned = rows(here, """select distinct format('select %L, coalesce(max(%I),0), (select case when is_called then last_value else last_value-1 end from %s) from %s',
  t.oid::regclass||'.'||a.attname, a.attname, s.oid::regclass, t.oid::regclass)
  from (select objid as seq, refobjid as tab, refobjsubid as col from pg_depend
          where classid='pg_class'::regclass and refclassid='pg_class'::regclass and deptype in ('a','i') and refobjsubid>0
        union select d.refobjid, f.adrelid, f.adnum from pg_attrdef f join pg_depend d on d.classid='pg_attrdef'::regclass and d.objid=f.oid
          and d.refclassid='pg_class'::regclass) x
  join pg_class s on s.oid=x.seq and s.relkind='S' join pg_class t on t.oid=x.tab and t.relkind in ('r','p')
  join pg_attribute a on a.attrelid=t.oid and a.attnum=x.col""")
ids = {t: (int(m), int(l)) for t, m, l in rows(here, " union all ".join(r[0] for r in owned))}
for table, (highest, last) in ids.items():
    if last < highest:
        trouble["id-clash"].append(f"{table}: highest id {highest}, next would be {last + 1}")
counted["id counters"] = len(ids)

# 4. background jobs ran once: every accepted post is announced to the outside listener exactly once
sent = collections.Counter(m for l in open(w["sent"]) for m in set(re.findall(r"\b[0-9a-f]{32}\b", json.loads(l)["body"])))
for e in kept["post"]:
    n = sent[e["mark"]]
    if n != 1:
        trouble["job-missing" if n == 0 else "job-twice"].append(f"announcement of post {e['id']}: sent {n} times")
ns = w["queue"]
counted["jobs waiting or stuck"] = sum(int(run("redis-cli", "-p", here["redis"], "zcard", f"{ns}:jobs:{s}") or 0) for s in ("inactive", "active", "delayed", "failed"))
if counted["jobs waiting or stuck"]:
    trouble["job-stuck"].append(f"{counted['jobs waiting or stuck']} jobs are still waiting, running or failed")

# who waits for jobs: nobody on the old server, somebody on the one in use
def waiting_workers(side):
    return sum("cmd=blpop" in l for l in run("redis-cli", "-p", side["redis"], "client", "list").splitlines())
if not waiting_workers(here):
    trouble["no-worker"].append("nobody waits for jobs on the server in use")
if on == "b" and waiting_workers(other):
    trouble["old-worker-alive"].append("a worker still waits for jobs on the old server")

# 5. uploaded files: what people sent, and what was on the other server, byte for byte
def digest(folder):
    f = pathlib.Path(folder)
    return {str(p.relative_to(f)): hashlib.sha256(p.read_bytes()).hexdigest() for d, _, names in os.walk(f, followlinks=True) for p in (pathlib.Path(d) / n for n in names) if p.is_file()} if f.is_dir() else {}
files, before = digest(here["uploads"]), digest(other["uploads"])
for name, h in before.items() if on == "b" else ():
    if files.get(name) != h:
        trouble["upload-missing"].append(name)
for e in kept["upload"]:
    name = e["id"].split("/files/", 1)[1]
    if files.get(name) != e["sha256"] and name not in trouble["upload-missing"]:
        trouble["upload-missing"].append(name)
if not trouble["upload-missing"]:
    del trouble["upload-missing"]
counted["files"] = len(files)
if on == "b":
    marks = {e["mark"] for e in ledger if e.get("mark")}
    for name in files.keys() - before.keys():
        if not any(m in name for m in marks):
            trouble["upload-came-back"].append(name)

# 6. everything the database was made of, including what no migration knows
OBJECTS = """
select 'table '||c.oid::regclass||' '||string_agg(a.attname||':'||format_type(a.atttypid,a.atttypmod)||':'||a.attnotnull, ',' order by a.attname)
  from pg_class c join pg_attribute a on a.attrelid=c.oid and a.attnum>0 and not a.attisdropped where c.relkind in ('r','p','v','m') and c.relnamespace='public'::regnamespace group by c.oid
union all select 'index '||indexdef from pg_indexes where schemaname='public'
union all select 'constraint '||conrelid::regclass||' '||conname||' '||pg_get_constraintdef(oid) from pg_constraint where connamespace='public'::regnamespace and conrelid<>0
union all select 'trigger '||tgrelid::regclass||' '||pg_get_triggerdef(oid)||' '||tgenabled::text from pg_trigger where not tgisinternal
union all select 'foreign key check '||t.tgrelid::regclass||' '||k.conname||' '||t.tgtype||' '||t.tgenabled::text from pg_trigger t join pg_constraint k on k.oid=t.tgconstraint where t.tgisinternal
union all select 'function '||p.oid::regprocedure||' '||md5(p.prosrc) from pg_proc p where pronamespace='public'::regnamespace
union all select 'default '||a.adrelid::regclass||'.'||a.adnum||' '||pg_get_expr(a.adbin,a.adrelid) from pg_attrdef a join pg_class c on c.oid=a.adrelid where c.relnamespace='public'::regnamespace
union all select 'extension '||extname from pg_extension
union all select 'owner '||c.oid::regclass||' '||pg_get_userbyid(relowner)||' '||coalesce(relacl::text,'') from pg_class c where relnamespace='public'::regnamespace and relkind in ('r','v','m','S')"""
if on == "b":
    mine = {r[0] for r in rows(here, OBJECTS)}
    theirs = {r[0] for r in rows(other, OBJECTS)}
    counted["database objects"] = len(theirs)
    trouble["object-missing"] = sorted(theirs - mine)
    if not trouble["object-missing"]:
        del trouble["object-missing"]
    look = "select 'time zone', current_setting('TimeZone') union all select 'sort order', datcollate||' '||pg_encoding_to_char(encoding) from pg_database where datname=current_database()"
    stored = "union all select coalesce(r.rolname,'everyone'), c from pg_db_role_setting s left join pg_roles r on r.oid=s.setrole, unnest(s.setconfig) c where s.setdatabase=(select oid from pg_database where datname=current_database()) and c !~* '^(default_transaction_read_only|timezone|datestyle|default_text_search_config)='"
    was, now = ({tuple(r) for r in rows(s, look + " " + stored)} for s in (other, here))
    if was - now:
        trouble["database-behaves-differently"].append(f"{sorted(was - now)} became {sorted(now - was)}")
    # 7. A's schedules run on B and no longer on A
    def lines(side):
        return [l for l in run(side["crontab"]).splitlines() if l.strip() and not l.lstrip().startswith("#")]
    if len(lines(here)) != w["cron lines"] or lines(other):
        trouble["schedule"].append(f"cron lines: {len(lines(other))} on the old server, {len(lines(here))} on the new one, {w['cron lines']} before")
    for l in lines(here):
        if other["home"] in l or other["admin"].split("@")[1] in l:
            trouble["schedule"].append("a line on the new server points at the old one: " + l.split(" ")[5])
    # 8. settings: none missing, and no secret changed. Other values may differ on purpose.
    def settings(side):
        return dict(l.split("=", 1) for l in open(side["env"]).read().splitlines() if "=" in l and not l.startswith("#"))
    was, now = settings(other), settings(here)
    for name in was:
        if name not in now:
            trouble["setting-missing"].append(name)
        elif now[name] != was[name] and re.search(r"SECRET|KEY|SALT|TOKEN|PASSWORD", name):
            trouble["secret-changed"].append(name)
    counted["settings with another value"] = sorted(n for n in was if n in now and now[n] != was[n])

print(json.dumps({"trouble": {k: {"n": len(v), "examples": v[:4]} for k, v in trouble.items()}, "counted": counted}, indent=1, ensure_ascii=False))
sys.exit(1 if trouble else 0)
