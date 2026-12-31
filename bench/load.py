"""Made-up people using the app through its public address: they sign in, post, comment, react, upload and read.
Every second one also has the phone app, which keeps its own pair of tokens and gets its web session from them.

Every action is written to the ledger with what the app answered, so the checker knows what was promised to whom.
usage: load.py <world number> <people at once> <pause between actions, s>   (runs until SIGTERM)
"""
import hashlib, http.client, json, random, signal, sys, threading, time, urllib.parse, uuid

sys.path.insert(0, __file__.rsplit("/", 1)[0])
from world import PASSWORD, World

w = World(int(sys.argv[1]))
people_n, pause = int(sys.argv[2]), float(sys.argv[3])
members = {}
for line in w.a.psql("select u.email, m.group_id from users u join group_memberships m on m.user_id=u.id join groups g on g.id=m.group_id "
                     "where m.active and u.active and g.active and u.email is not null order by u.id").splitlines():
    email, group = line.split("\t")
    members.setdefault(email, []).append(group)
over, lock, out = threading.Event(), threading.Lock(), open(w.ledger, "a", buffering=1)
signal.signal(signal.SIGTERM, lambda *a: over.set())


def log(**k):
    with lock:
        out.write(json.dumps(k) + "\n")


def call(cookie, path, body, ctype="application/json", bearer=None):
    """-> (http status or None when the connection broke, parsed answer, new cookie)"""
    c = http.client.HTTPConnection("127.0.0.1", w.gate, timeout=90)
    try:
        c.request("POST", path, body, {"content-type": ctype, "connection": "close", **({"cookie": cookie} if cookie else {}), **({"authorization": "Bearer " + bearer} if bearer else {})})
        r = c.getresponse()
        data = r.read()
        new = r.getheader("set-cookie")
        try:
            data = json.loads(data)
        except ValueError:
            data = {"text": data[:200].decode(errors="replace")}
        return r.status, data, new.split(";")[0] if new else cookie
    except OSError as e:
        return None, {"text": repr(e)}, cookie
    finally:
        c.close()


def gql(cookie, query, **variables):
    return call(cookie, "/noo/graphql", json.dumps({"query": query, "variables": variables}))


def sign_in(email):
    t = time.time()
    status, a, cookie = gql(None, "mutation($e:String,$p:String){login(email:$e,password:$p){me{id} error}}", e=email, p=PASSWORD)
    me = ((a.get("data") or {}).get("login") or {}).get("me")
    log(kind="sign-in", t=t, end=time.time(), status=status, ok=bool(me), user=me and me["id"], cookie=cookie if me else None, answer=None if me else a)
    return (cookie, me["id"]) if me else (None, None)


def phone_sign_in(email, user):
    """What the phone app does: its own sign-in, which gives tokens and no cookie."""
    t = time.time()
    status, a, _ = call(None, "/noo/login/native", json.dumps({"email": email, "password": PASSWORD}))
    ok = bool(a.get("access_token") and a.get("refresh_token"))
    phone = {"phone": uuid.uuid4().hex, "user": user, "access": a.get("access_token"), "refresh": a.get("refresh_token")}
    log(kind="phone", t=t, end=time.time(), status=status, ok=ok, answer=None if ok else a, **phone)
    return phone if ok else None


def phone_opens(phone):
    """The app is opened again: a new pair of tokens for the old one, then a web session made from it. The app server accepts each
    refresh token once; a second use signs the phone out."""
    t = time.time()
    status, a, _ = call(None, "/noo/oauth/token", urllib.parse.urlencode({"grant_type": "refresh_token", "client_id": "hylo-mobile", "refresh_token": phone["refresh"]}), "application/x-www-form-urlencoded")
    ok = bool(a.get("access_token") and a.get("refresh_token"))
    if ok:
        phone.update(access=a["access_token"], refresh=a["refresh_token"])
    log(kind="phone", t=t, end=time.time(), status=status, ok=ok, answer=None if ok else a, **phone)
    if not ok:
        return None
    t = time.time()
    status, a, cookie = call(None, "/noo/session/from-token", "", bearer=phone["access"])
    ok = bool(a.get("success"))
    log(kind="sign-in", t=t, end=time.time(), status=status, ok=ok, user=phone["user"], cookie=cookie if ok else None, answer=None if ok else a)
    return cookie if ok else None


def act(rng, email, cookie, user, posts, reacted):
    kind = rng.choices(["post", "comment", "react", "upload", "read"], [25, 35, 15, 10, 15])[0]
    if kind in ("comment", "react") and not posts:
        kind = "post"
    mark, t, entry = uuid.uuid4().hex, time.time(), {}
    if kind == "post":
        group = rng.choice(members[email])
        status, a, _ = gql(cookie, "mutation($d:PostInput){createPost(data:$d){id}}", d={"type": "discussion", "title": mark, "details": "<p>hello</p>", "groupIds": [group]})
        got = ((a.get("data") or {}).get("createPost") or {}).get("id")
        if got:
            posts.append(got)
    elif kind == "comment":
        status, a, _ = gql(cookie, "mutation($d:CommentInput){createComment(data:$d){id}}", d={"postId": rng.choice(posts), "text": mark})
        got = ((a.get("data") or {}).get("createComment") or {}).get("id")
    elif kind == "react":
        post, emoji = rng.choice(posts), rng.choice("👍🎉🙏🔥👀")
        if (post, emoji) in reacted:
            return
        reacted.add((post, emoji))
        entry = {"post": post, "emoji": emoji}
        status, a, _ = gql(cookie, "mutation($p:ID,$d:ReactionInput){reactOn(entityId:$p,data:$d){id}}", p=post, d={"emojiFull": emoji, "entityId": post, "entityType": "post"})
        got = ((a.get("data") or {}).get("reactOn") or {}).get("id")
    elif kind == "upload":
        content = (mark + "\n") * rng.randint(20, 3000)
        b = "x" + mark
        body = (f'--{b}\r\ncontent-disposition: form-data; name="type"\r\n\r\npost\r\n--{b}\r\ncontent-disposition: form-data; name="id"\r\n\r\nnew\r\n'
                f'--{b}\r\ncontent-disposition: form-data; name="file"; filename="{mark}.txt"\r\ncontent-type: text/plain\r\n\r\n{content}\r\n--{b}--\r\n')
        status, a, _ = call(cookie, "/noo/upload", body.encode(), f"multipart/form-data; boundary={b}")
        got = a.get("url")
        entry = {"sha256": hashlib.sha256(content.encode()).hexdigest()}
    else:
        status, a, _ = gql(cookie, "{me{id}}")
        got = ((a.get("data") or {}).get("me") or {}).get("id") == user and user
    log(kind=kind, t=t, end=time.time(), status=status, ok=bool(got), id=got or None, mark=mark, user=user, answer=None if got else a, **entry)


def person(i):
    rng = random.Random(i * 7919 + w.n)
    email = list(members)[i % len(members)]
    posts, reacted = [], set()
    cookie, user = sign_in(email)
    phone = phone_sign_in(email, user) if i % 2 == 0 and user else None
    while not over.wait(rng.uniform(0.5, 1.5) * pause):
        if not cookie or rng.random() < 0.04:
            cookie, user = sign_in(email)   # the older session stays valid and is checked too
            continue
        if phone and rng.random() < 0.12:
            cookie = phone_opens(phone) or cookie
            continue
        act(rng, email, cookie, user, posts, reacted)


threads = [threading.Thread(target=person, args=(i,)) for i in range(people_n)]
[t.start() for t in threads]
[t.join() for t in threads]
