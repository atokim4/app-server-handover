"""Moves with one thing done wrong each, and two that differ without harm. The mover's own comparison is off in all of them:
the question is whether the separate checker sees the trouble."""
import pathlib, re, sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent / "move"))
from mover import Move, sh, stop


class Build(Move):
    verify = False
    symptom = None


class CookieSecretChanged(Build):
    symptom = "session-refused"
    def settings(self):
        super().settings()
        t = self.b.envfile.read_text()
        self.b.envfile.write_text(re.sub(r"^COOKIE_SECRET=.*$", "COOKIE_SECRET=a-new-one-because-it-looked-safer", t, flags=re.M))


class RedisLeftBehind(Build):
    symptom = "session-gone"
    def follow_redis(self): pass
    def promote_redis(self): pass


class IdCounterNotAdvanced(Build):
    """The usual repair script advances counters that belong to a column. This one is only named in the column's default, so it stayed behind."""
    symptom = "id-clash"
    def swap_database(self):
        self.b.psql("select setval('comment_seq', (select max(id)-40 from comments))", db="hylo_next")
        super().swap_database()


class WorkerOnBoth(Build):
    """Nobody knew there was a worker on the old server: Redis is copied while jobs wait, then both workers do them."""
    symptom = "job-twice"
    PAUSE = ["hold", "promote_redis", "freeze_a", "final_database", "final_uploads", "swap_database", "switch"]
    def stop_background(self):
        self.saved_cron = self.cron(self.a)
        self.cron(self.a, "")


class UploadsForgotten(Build):
    symptom = "upload-missing"
    def uploads(self): self.b.uploads.mkdir(exist_ok=True)


class HandMadeMissing(Build):
    """The database on B was built from the repo's migrations, so what was made by hand isn't there."""
    symptom = "object-missing"
    def swap_database(self):
        self.b.psql("drop table member_notes; drop index posts_recent_by_hand; drop function touch_member_notes()", db="hylo_next")
        super().swap_database()


class WritesAfterCopy(Build):
    """The address was held only for the switch, not for the copy."""
    symptom = "lost-write"
    PAUSE = ["final_database", "final_uploads", "hold", "promote_redis", "swap_database", "switch"]


class HarmlessSettings(Build):
    """Control: other log level, extra unknown setting, reordered env file."""
    def settings(self):
        super().settings()
        t = self.b.envfile.read_text().replace("SAILS_LOG_LEVEL=debug", "SAILS_LOG_LEVEL=info")
        self.b.envfile.write_text("NEW_SERVER_NOTE=hello\n" + "\n".join(sorted(t.splitlines())) + "\n")


class HarmlessDatabase(Build):
    """Control: counters further ahead than needed, table rewritten in another order, statistics refreshed."""
    def swap_database(self):
        self.b.psql("select setval('comment_seq', nextval('comment_seq')+1000); select setval('post_seq', nextval('post_seq')+1000)", db="hylo_next")
        self.b.psql("cluster comments using pk_comment; vacuum full posts; analyze", db="hylo_next")
        super().swap_database()


FAULTS = [CookieSecretChanged, RedisLeftBehind, IdCounterNotAdvanced, WorkerOnBoth, UploadsForgotten, HandMadeMissing, WritesAfterCopy]
CONTROLS = [HarmlessSettings, HarmlessDatabase]
BY_NAME = {c.__name__: c for c in FAULTS + CONTROLS}
