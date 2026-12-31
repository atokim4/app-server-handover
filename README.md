# app-server-handover

The developer is gone and someone else has to take over the server. This repo practises that on a real app that isn't mine:
[Hylo](https://github.com/Hylozoic/hylo), a public community app (Node, GraphQL, Postgres with PostGIS, Redis), filled with its own made-up data.

- **`inventory/`** lists what the app depends on, from the repo *and* the running server: settings nobody documented, outside services, schedules, processes, files, things made by hand in the database. Read-only, never prints a secret.
- **`move/`** moves the app from server A to server B while people use it. New requests wait for a few seconds, then continue on B.
- **`check/`** is a separate program that finds out whether the move kept every promise. It shares no code with the mover.
- **`faults/`** are seven moves with one mistake each, to prove that the checker sees them, and two harmless variants it must leave alone.

A personal practice project. I'm not connected to Hylo, and nothing here touches their servers.

## Results

Measured 2026-12-31 on one Linux machine with four cores, six made-up people using the app at once (`bench/load.py`). A second bench ran beside the ten moves, so the slow pauses are those of a busy machine.

| | |
| --- | --- |
| moves in a row without trouble | 10 of 10 |
| what people did meanwhile | 1,571 posts, comments, reactions and uploads accepted; none lost, none doubled, no request refused |
| still signed in afterwards | all 257 web sessions, all 30 phone sign-ins |
| pause, as a new request sees it | median 3.3 s, longest 6.6 s; the longest anybody waited for one answer was 7.6 s |
| the seven mistakes | each one caught by the symptom written down for it beforehand |
| the two harmless variants | left alone |
| move broken off before the switch: four planted failures, a failing Redis, Ctrl-C, `kill` twice | server A back at work each time |
| twenty kinds of damage done to B afterwards | each one named |

The ten moves use the same made-up people and nearly the same clicks, so they show that it repeats, not that it copes with every app. Two AI agents whose only job was to break it did break earlier versions; the table is for the version after their findings were fixed.

## Try it

Linux x64, Python 3.11+, git, curl, rsync, openssl, about 2 GB of disk, 3 GB of free memory per world. Don't clone it into a `/tmp` that lives in memory. No root, no Docker; everything runs as plain processes on 127.0.0.1.

```bash
bench/fetch.sh                      # Postgres, Redis, Node and Hylo at a fixed commit into ../lab, about a minute
python3 bench/world.py template     # server A "as he left it"
python3 bench/run.py 1 Move ../results/one.json          # one move under live use, checked
python3 bench/run.py 1 CookieSecretChanged ../results/fault.json   # one with a mistake in it
python3 -m unittest discover tests  # the address switch by itself
```

Three longer cases, each with a world number and a file for the result:

- `faults/after.py 1 ../results/after.json` damages server B in twenty ways after a clean move; the checker has to name each one.
- `faults/busy_worker.py 1 ../results/busy.json` is a worker that never has a free moment. The move must give up and leave exactly one worker.
- `faults/interrupted.py 1 ../results/interrupted.json` breaks a move off by a failing Redis, by Ctrl-C in the pause and by `kill` at two moments. Server A must be back at work each time. Then a move must go through although somebody has a tab open.

The downloads have to stay in `../lab`, next to the repo. Several moves side by side: `python3 bench/batch.py ../results/batch 2 1 Move Move Move`.
`fail:<step>` instead of `Move` makes the mover fail after that step, to see the way back.

The inventory on a running server A:

```bash
export LAB=$(realpath ../lab) PATH=$(realpath ../lab)/env/bin:$PATH
python3 bench/world.py up 5; DB=$(bench/expected-db.sh up); H=$LAB/worlds/w5/a
python3 inventory/inventory.py --repo $LAB/hylo/apps/backend --env $H/server.env --home $H --crontab $H/bin/crontab --expected-db $DB
python3 bench/world.py down 5; bench/expected-db.sh down
```

## How the move works

1. **Before.** Copy settings (only the addresses change), roles and uploads. Rehearse the database copy. B's Redis follows A's. The app starts on B. A's schedules stop, and its worker stops *between two jobs*.
2. **Pause.** New requests wait at the public address, running ones finish. A stands still and turns read-only. Final database copy and uploads, B's Redis takes over, row counts, id counters and one signed-in session are compared, the address switches, the waiting requests go on to B.
3. **After.** Worker and schedules start on B. A keeps its data, read-only, with its app stopped.

A failure before the switch puts A back to work, in every case tried so far, Ctrl-C and `kill` included (`kill -9` and a power cut are not covered). After the switch there is no way back with this tool. A second Ctrl-C while A is being put back is meant to be ignored; eight in a row did no harm, but I can't rule out a moment where it does.

## What this app taught

- A plain SIGTERM to the worker left 10 jobs marked "active", and its queue doesn't run those again. The mover freezes the process, looks at the queue, and only ends it when it holds no job.
- "Stop the worker" has a second trap: when the tool gives up because the worker is busy, starting it "again" on the way back gives you two. In an early version 34 jobs ran twice that way, found by an AI agent set on breaking it and not by my own tests.
- Ctrl-C during the pause was worse than any failure I had planted: in the first versions visitors kept waiting until they got an error, the database stayed read-only and no worker was left. An AI agent I had set on breaking it found that, together with an upload that broke off and blocked the move, and a worker that stayed frozen when Redis failed at the wrong moment.
- The web app keeps a stream of updates open for every open tab. A move that waits until no request is running waits forever; these streams are now left out of the count and closed at the switch, so that the browser opens them again on B.
- An upload folder that is only a link to a second disk copies as a link. It looks fine until the old server is switched off.
- Ten of the 91 id counters, those of users, posts and comments among them, are only named in a column default. A repair script built on `pg_get_serial_sequence` skips them.
- A new cookie secret signs everybody out of the web app even when every session was copied.
- The phone app has its own sign-in: an access token and a refresh token that works once, both in Postgres. A refresh answered by the old server after the copy would leave that phone with a token the new one has never seen, so these requests are held like the rest.
- Set up the documented way (schema file first, all migrations marked as done), a new database lacks the row that lets the phone app sign in. The web works and every phone gets "client not found". One more reason to copy the database and not rebuild it.

## Limits

One app, one server each, both on the same machine; a database of about 25 MB, and the pause grows with its size. Same Postgres major version on both sides. The Redis step needs `REPLICAOF`, which managed Redis usually blocks. The checker is for the minutes after a move: an old post that somebody edits later counts as changed. Settings that differ and aren't secrets are listed, not judged. Not tried: the phone app itself (the bench sends the requests it makes for signing in and refreshing, no phone or emulator was involved), object storage, managed databases, websockets, a real DNS or proxy change, real users. In the bench the crontab is a file and no schedule fires during a move. Slack is played by a small local listener, and the uploads folder is a stand-in for S3 that I planted.

MIT licence for this repo. Hylo is Apache-2.0 and is downloaded, not included.
