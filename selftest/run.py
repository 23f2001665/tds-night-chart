"""Offline end-to-end test: a fake exam server plus a throwaway git remote. Nothing reaches the real exam or GitHub.

Run: AIPIPE_TOKEN=... python selftest/run.py [pictures|hover|badlogin]     (PW_CHANNEL=chrome uses installed Chrome)
"""
import http.server
import json
import os
import random
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from urllib.parse import parse_qs, urlparse

case = sys.argv[1] if len(sys.argv) > 1 else "pictures"
here = os.path.dirname(os.path.abspath(__file__))
tmp = tempfile.mkdtemp()
work, remote = os.path.join(tmp, "repo"), os.path.join(tmp, "remote.git")
shutil.copytree(os.path.dirname(here), work, ignore=shutil.ignore_patterns(".git", "work", "__pycache__"))


def git(*a, cwd=work):
    return subprocess.run(["git", *a], cwd=cwd, check=True, capture_output=True, text=True).stdout


git("init", "-q", "--bare", "-b", "main", remote)
git("init", "-q", "-b", "main")
git("config", "user.name", "test")
git("config", "user.email", "test@localhost")
git("add", "-A")
git("commit", "-qm", "start")
git("remote", "add", "origin", remote)
git("push", "-q", "origin", "main")

truth = {f"D{i:02d}": random.randint(10000, 99999) for i in range(1, 13)}
login, sign = "tester" + "@" + "localhost", "v2." + "1234567890.fake+sign/key=="  # split so that this file does not match the leak scan
deadline, best, log = time.time() + 280, 0.0, []


class H(http.server.BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def reply(self, code, body, kind="application/json"):
        self.send_response(code)
        self.send_header("Content-Type", kind)
        self.end_headers()
        self.wfile.write((body if isinstance(body, str) else json.dumps(body)).encode())

    def do_GET(self):
        u = urlparse(self.path)
        q = {k: v[0] for k, v in parse_qs(u.query).items()}
        if case == "badlogin" or (q.get("email"), q.get("quizSign")) != (login, sign):
            return self.reply(401, {"error": "bad sign-in"})
        if u.path == "/night-chart-status":
            iso = time.strftime("%Y-%m-%dT%H:%M:%S.000Z", time.gmtime(deadline))
            return self.reply(200, {"active": True, "deadline": iso, "score": best, "history": []})
        page = open(os.path.join(here, f"{case}.html"), encoding="utf-8").read()
        self.reply(200, page.replace("__VALUES__", json.dumps(truth)), "text/html; charset=utf-8")

    def do_POST(self):
        global best
        d = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        sha = re.fullmatch(r"https://github\.com/test/repo/blob/([0-9a-f]{40})/report\.json", d["url"]).group(1)
        rep = json.loads(git("show", f"{sha}:report.json", cwd=remote))
        for f in ("README.md", "extract.txt"):
            git("show", f"{sha}:{f}", cwd=remote)
        ok = sum(rep["values"].get(k) == v for k, v in truth.items())
        log.append(ok)
        best = max(best, ok / len(truth))
        self.reply(200, {"correct": ok, "total": len(truth), "score": best})


srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
threading.Thread(target=srv.serve_forever, daemon=True).start()
env = dict(os.environ, EXAM_BASE=f"http://127.0.0.1:{srv.server_port}", EXAM_EMAIL=login, QUIZ_SIGN=sign,
           GITHUB_REPOSITORY="test/repo", RUN_MINUTES="4", POLL_SECONDS="0.2")
t = time.time()
r = subprocess.run([sys.executable, "watcher.py"], cwd=work, env=env, capture_output=True, text=True)
out = r.stdout + r.stderr
print(out[-3500:])
history = git("log", "-p", "main", cwd=remote)
leaks = [n for n, s in (("sign-in", sign), ("email", login), ("AI token", os.environ.get("AIPIPE_TOKEN") or "\0")) if s in out or s in history]
stopped = os.path.exists(os.path.join(work, "work", "stop"))
good = (r.returncode != 0 and not log and stopped) if case == "badlogin" else (best == 1 and stopped)
print(f"[{case}] {'PASS' if good and not leaks else 'FAIL'}: correct per submission {log} of 12, leaks {leaks}, {time.time() - t:.0f}s")
shutil.rmtree(tmp)
sys.exit(0 if good and not leaks else 1)
