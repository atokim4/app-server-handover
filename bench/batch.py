"""Runs several measured moves side by side, each in its own world. usage: batch.py <folder> <at once> <first world> <what> [<what> ...]"""
import concurrent.futures as cf, pathlib, queue, subprocess, sys

here = pathlib.Path(__file__).resolve().parent
folder, n, first = pathlib.Path(sys.argv[1]), int(sys.argv[2]), int(sys.argv[3])
worlds = queue.Queue()
[worlds.put(first + i) for i in range(n)]
seen = {}


def one(job):
    i, what = job
    w = worlds.get()
    try:
        r = subprocess.run([sys.executable, here / "run.py", str(w), what, folder / f"{i:02d}-{what.replace(':', '-')}.json"], capture_output=True, text=True)
        print(f"{i:02d}", (r.stdout or "BROKE " + r.stderr[-700:]).strip(), flush=True)
        return r.returncode
    finally:
        worlds.put(w)


with cf.ThreadPoolExecutor(n) as ex:
    sys.exit(1 if any(ex.map(one, enumerate(sys.argv[4:], 1))) else 0)
