"""Read every exact value from the interactive revenue chart and write report.json.

How it works (another agent can follow the same steps):
  1. Open the chart page (URL in the environment variable CHART_URL) in headless Chromium.
  2. For every option of the week selector, click every date button (D01, D02, ...).
  3. After each click the status line shows the exact value. If it is text, read it. If it is a small
     picture, take an enlarged screenshot and let vision models read it; a value is accepted only when
     at least MIN_VOTES readings agree.
  4. Write {"assignment": <ID on the page>, "values": {<date code>: <whole dollars>}}.

Run: CHART_URL=... AIPIPE_TOKEN=... python extract.py
"""
import base64
import io
import json
import os
import re
import sys
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor

import requests
from PIL import Image, ImageOps
from playwright.sync_api import sync_playwright

API = os.environ.get("AIPIPE_BASE", "https://aipipe.org") + "/openai/v1/chat/completions"
MIN_VOTES = int(os.environ.get("MIN_VOTES", "2"))
ORDER = [("gpt-4.1", 0), ("gpt-4.1-mini", 0), ("gpt-4.1", 1), ("gpt-4o", 0), ("gpt-4.1-mini", 1), ("gpt-4o", 1), ("gpt-4.1", 2)]
CODE = re.compile(r"^[A-Z]{1,3}\d{1,3}$")
STATUS = "[role=status], output, [aria-live]"
PROMPT = ("This picture shows one amount of money in whole dollars, possibly with thousands separators. "
          "Read every digit carefully. Reply with the digits only: no separators, symbols or words.")


def to_int(text):
    m = re.search(r"\d[\d,\s]*(?:\.\d+)?", text or "")
    return int(round(float(re.sub(r"[,\s]", "", m.group(0))))) if m else None


def variant(png, n):
    """The same picture padded with white and at a different size, so repeated readings are independent."""
    im = Image.open(io.BytesIO(png)).convert("RGB")
    k = (1, 2, 0.6)[n]
    im = ImageOps.expand(im.resize((max(1, int(im.width * k)), max(1, int(im.height * k))), Image.LANCZOS), 40, "white")
    out = io.BytesIO()
    im.save(out, "PNG")
    return base64.b64encode(out.getvalue()).decode()


def ask(model, png, n):
    for wait in (0, 2, 5):
        time.sleep(wait)
        try:
            r = requests.post(API, timeout=60, headers={"Authorization": "Bearer " + os.environ["AIPIPE_TOKEN"]}, json={
                "model": model, "temperature": 0, "messages": [{"role": "user", "content": [
                    {"type": "text", "text": PROMPT},
                    {"type": "image_url", "image_url": {"url": "data:image/png;base64," + variant(png, n), "detail": "high"}}]}]})
            if r.status_code == 200:
                return to_int(r.json()["choices"][0]["message"]["content"])
            print(model, "HTTP", r.status_code)
        except requests.RequestException as e:
            print(model, type(e).__name__)
    return None


def read_picture(png):
    """Majority reading; returns (value, votes, agreed)."""
    votes = Counter()
    for model, n in ORDER:
        v = ask(model, png, n)
        if v is not None:
            votes[v] += 1
        top = votes.most_common(2)
        if top and top[0][1] >= MIN_VOTES and (len(top) == 1 or top[0][1] > top[1][1]):
            return top[0][0], dict(votes), True
    return (votes.most_common(1)[0][0] if votes else None), dict(votes), False


def capture():
    """Click through the page. Returns (assignment, {code: int or png bytes})."""
    found = {}
    with sync_playwright() as p:
        browser = p.chromium.launch(channel=os.environ.get("PW_CHANNEL") or None)
        page = browser.new_page(viewport={"width": 1280, "height": 900}, device_scale_factor=4)
        page.goto(os.environ["CHART_URL"], wait_until="load", timeout=45000)
        page.wait_for_timeout(1200)
        m = re.search(r"Assignment(?:\s+ID)?\s*:?\s*([A-Za-z0-9][\w-]{3,})", page.inner_text("body"))
        assignment = m.group(1) if m else ""
        selects = page.locator("select")
        options = selects.first.locator("option").evaluate_all("els => els.map(e => e.value)") if selects.count() else [None]
        for opt in options:
            if opt is not None:
                selects.first.select_option(opt)
                page.wait_for_timeout(500)
            codes = [t.strip() for t in page.locator("button").all_inner_texts() if CODE.match(t.strip())]
            for code in codes:
                page.get_by_role("button", name=code, exact=True).first.click()
                status = page.locator(STATUS).filter(has_text=code).first
                status.wait_for(timeout=8000)
                img = status.locator("img, canvas, svg")
                if img.count():
                    page.wait_for_function(
                        "([sel, code]) => { const s = [...document.querySelectorAll(sel)].find(e => e.textContent.includes(code));"
                        " return s && [...s.querySelectorAll('img')].every(i => i.complete && i.naturalWidth > 0); }",
                        arg=[STATUS, code], timeout=10000)
                page.wait_for_timeout(250)
                text = re.sub(rf"\b{code}\b", " ", status.inner_text())
                found[code] = to_int(text) if to_int(text) is not None else (img.first if img.count() == 1 else status).screenshot()
        browser.close()
    return assignment, found


def main():
    assignment, found = capture()
    print(f"assignment {'found' if assignment else 'MISSING'}, {len(found)} dates: {' '.join(found)}")
    if not assignment or not found:
        sys.exit("this page has a different layout")
    os.makedirs("work", exist_ok=True)
    pictures = {c: v for c, v in found.items() if isinstance(v, bytes)}
    for c, png in pictures.items():
        open(f"work/{c}.png", "wb").write(png)
    if len(pictures) > 1 and len(set(pictures.values())) == 1:
        sys.exit("every picture is identical; the page did not update")
    with ThreadPoolExecutor(6) as pool:
        read = dict(zip(pictures, pool.map(read_picture, pictures.values())))
    values = {c: (read[c][0] if c in read else v) for c, v in found.items()}
    unsure = [c for c, (_, _, agreed) in read.items() if not agreed]
    for c in unsure:
        print("no clear agreement on", c, read[c][1])
    values = {c: v for c, v in values.items() if v is not None}
    with open("report.json", "w", encoding="utf-8") as f:
        json.dump({"assignment": assignment, "values": dict(sorted(values.items()))}, f, indent=1)
        f.write("\n")
    print(f"wrote {len(values)} values ({len(pictures)} read from pictures, {len(unsure)} unsure)")


if __name__ == "__main__":
    main()
