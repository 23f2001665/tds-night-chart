"""Night-chart watcher for TDS GA6 question 2. Runs in GitHub Actions.

Polls the chart status every 30 s. When a chart opens: extract the values, commit report.json, extract.txt
and README.md, submit the commit permalink, and retry until full marks or the chart closes.
Attempts 1 and 2 use extract.py; later ones (or an unknown page layout) use the tool-using agent, agent.py.

Secrets come only from env vars (EXAM_EMAIL, QUIZ_SIGN, AIPIPE_TOKEN) and are never written to the repo.
"""
import json
import os
import re
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone

BASE = os.environ.get("EXAM_BASE", "https://exam.sanand.workers.dev")
QID = "q-night-chart-server"
EMAIL = os.environ.get("EXAM_EMAIL", "").strip()
SIGN = os.environ.get("QUIZ_SIGN", "").strip()
RUN_MINUTES = float(os.environ.get("RUN_MINUTES", "330"))
POLL_SECONDS = float(os.environ.get("POLL_SECONDS", "30"))
MAX_ATTEMPTS = int(os.environ.get("MAX_ATTEMPTS", "5"))
REPO = os.environ.get("GITHUB_REPOSITORY", "")
ROOT = os.path.dirname(os.path.abspath(__file__))
WORK = os.path.join(ROOT, "work")
FILES = ("report.json", "extract.txt", "README.md")
IST = timezone(timedelta(hours=5, minutes=30))
SECRETS = sorted({v for s in (EMAIL, SIGN, os.environ.get("AIPIPE_TOKEN", "")) if s
                  for v in (s, urllib.parse.quote(s, safe=""), urllib.parse.quote_plus(s))}, key=len, reverse=True)


class AuthError(Exception):
    pass


def mask(text):
    for s in SECRETS:
        text = text.replace(s, "***")
    return re.sub(r"v2\.\d{9,}\.[^\s\"'&]+", "***", text)


def log(*a):
    print(datetime.now(IST).strftime("%H:%M:%S IST"), mask(" ".join(map(str, a))), flush=True)


def params():
    return urllib.parse.urlencode({"email": EMAIL, "quizSign": SIGN, "questionId": QID})


def http(url, data=None):
    req = urllib.request.Request(url, json.dumps(data).encode() if data is not None else None,
                                 {"User-Agent": "night-chart-watcher", "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            return r.status, r.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode("utf-8", "replace")


def status():
    code, text = http(f"{BASE}/night-chart-status?{params()}")
    if code in (400, 401, 403):
        raise AuthError(f"HTTP {code}: {text[:200]}")
    if code != 200:
        raise RuntimeError(f"HTTP {code}: {text[:200]}")
    return json.loads(text)


def submit(permalink):
    code, text = http(f"{BASE}/night-chart-submit", {"email": EMAIL, "quizSign": SIGN, "url": permalink})
    try:
        j = json.loads(text)
        j = j if isinstance(j, dict) else {"error": str(j)[:300]}
    except ValueError:
        j = {"error": text[:300]}
    j["_http"] = code
    return j


def deadline_ts(st):
    d = st.get("deadline")
    try:
        if isinstance(d, (int, float)):
            return d / 1000 if d > 1e11 else float(d)
        return datetime.fromisoformat(d.replace("Z", "+00:00")).timestamp()
    except (AttributeError, ValueError):
        return time.time() + 15 * 60


def git(*args):
    r = subprocess.run(["git", *args], cwd=ROOT, capture_output=True, text=True)
    if r.returncode != 0:
        raise RuntimeError(f"git {args[0]} failed: {r.stderr.strip()[:300]}")
    return r.stdout.strip()


def validate():
    for f in FILES:
        text = open(os.path.join(ROOT, f), encoding="utf-8").read()
        if mask(text) != text or re.search(r"[\w.+-]+(?:@|%40)[\w-]+\.[a-z]{2,}", text, re.I):
            raise ValueError(f"{f} contains an email address, token or sign-in link")
    rep = json.load(open(os.path.join(ROOT, "report.json"), encoding="utf-8"))
    vals = rep.get("values")
    if not (isinstance(rep.get("assignment"), str) and rep["assignment"]):
        raise ValueError("missing assignment")
    if not (isinstance(vals, dict) and vals and all(type(v) is int for v in vals.values())):
        raise ValueError("values must map date codes to integers")
    return rep


def run(cmd, limit, **env):
    """Run a step; its output is masked and printed."""
    base = {k: v for k, v in os.environ.items() if k not in ("EXAM_EMAIL", "QUIZ_SIGN", "GH_TOKEN", "GITHUB_TOKEN")}
    try:
        r = subprocess.run(cmd, cwd=ROOT, env={**base, **env}, capture_output=True, text=True, timeout=max(20, limit))
        out, code = r.stdout + r.stderr, r.returncode
    except subprocess.TimeoutExpired:
        out, code = "timed out", 1
    print(mask(out[-4000:]), flush=True)
    return code


def produce(attempt, chart_url, deadline, feedback, use_agent):
    """Create report.json and extract.txt. Returns True if a new report was made."""
    for f in ("report.json", "extract.txt"):
        if os.path.exists(os.path.join(ROOT, f)):
            os.remove(os.path.join(ROOT, f))
    left = deadline - time.time() - 25
    if not use_agent:
        log(f"attempt {attempt}: extract.py")
        if run([sys.executable, "extract.py"], min(240, left), CHART_URL=chart_url, MIN_VOTES=str(1 + attempt)) == 0:
            shutil.copy(os.path.join(ROOT, "extract.py"), os.path.join(ROOT, "extract.txt"))
            return True
        return False
    log(f"attempt {attempt}: agent.py")
    os.makedirs(WORK, exist_ok=True)
    prompt = open(os.path.join(ROOT, "agent_prompt.md"), encoding="utf-8").read()
    pfile = os.path.join(WORK, "prompt.md")
    open(pfile, "w", encoding="utf-8").write(prompt + (f"\n\n## Feedback on the previous attempt\n{feedback}\n" if feedback else ""))
    run([sys.executable, "agent.py", pfile], min(900, left), CHART_URL=chart_url, AGENT_DEADLINE=str(deadline - 40))
    return os.path.exists(os.path.join(ROOT, "report.json"))


def publish(attempt):
    git("add", *FILES)
    if git("status", "--porcelain", "--", *FILES):
        git("commit", "-qm", f"Night chart report, attempt {attempt}", "--", *FILES)
    git("push", "-q", "origin", "HEAD:main")
    return f"https://github.com/{REPO}/blob/{git('rev-parse', 'HEAD')}/report.json"


def handle_open_chart(st):
    """Returns True on full marks."""
    deadline = deadline_ts(st)
    log(f"CHART OPEN, {(deadline - time.time()) / 60:.1f} min left")
    chart_url = f"{BASE}/questionData?{params()}"
    feedback, use_agent = "", False
    for attempt in range(1, MAX_ATTEMPTS + 1):
        if deadline - time.time() < 45:
            log("too close to the deadline; stopping")
            return False
        try:
            if not produce(attempt, chart_url, deadline, feedback, use_agent):
                use_agent = True
                continue
            rep = validate()
            link = publish(attempt)
            res = submit(link)
        except Exception as e:
            feedback = f"Your output was rejected: {mask(str(e))}"
            log(f"attempt {attempt} failed: {type(e).__name__}: {e}")
            use_agent = attempt >= 2
            continue
        shown = {k: v for k, v in res.items() if k in ("correct", "total", "score", "error", "message", "_http")}
        log(f"submitted {len(rep['values'])} values; result: {shown}")
        if res.get("correct") is not None and res.get("correct") == res.get("total"):
            log("FULL MARKS")
            return True
        feedback = (f"The grader said: {mask(json.dumps(shown))}. The report had {len(rep['values'])} dates. "
                    "Check that every date is included and read each value again.")
        use_agent = attempt >= 2
    return False


def stop_chain(reason):
    os.makedirs(WORK, exist_ok=True)
    open(os.path.join(WORK, "stop"), "w").write(reason)


def main():
    if not (EMAIL and SIGN):
        sys.exit("EXAM_EMAIL and QUIZ_SIGN are required")
    end, auth_failures, polls = time.time() + RUN_MINUTES * 60, 0, 0
    while time.time() < end:
        try:
            st = status()
            auth_failures = 0
        except AuthError as e:
            auth_failures += 1
            log("sign-in refused:", e)
            if auth_failures >= 5:
                stop_chain("sign-in refused")
                sys.exit("The exam refuses the sign-in. Check EXAM_EMAIL and put a fresh QUIZ_SIGN in the secrets.")
            time.sleep(POLL_SECONDS)
            continue
        except Exception as e:  # network trouble: keep trying for the whole run
            log("status error:", type(e).__name__, e)
            time.sleep(POLL_SECONDS)
            continue
        if polls % 20 == 0:
            log(f"watching; chart {'open' if st.get('active') else 'closed'}, best score {st.get('score')}")
        polls += 1
        if (st.get("score") or 0) >= 1:
            log("already have full marks")
            stop_chain("full marks")
            return
        if st.get("active"):
            if handle_open_chart(st):
                stop_chain("full marks")
                return
        time.sleep(POLL_SECONDS)
    log("run finished")


if __name__ == "__main__":
    main()
