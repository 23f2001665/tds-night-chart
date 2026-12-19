# Night chart agent

An unattended agent for "The chart without a CSV" (TDS GA6).

- `watcher.py` runs in GitHub Actions and checks the chart status every 30 seconds.
- `extract.py` opens the chart in a headless browser, goes through every week and date, and reads each exact value.
  Values drawn as pictures are read by vision models, and a value counts only when several readings agree.
- If the page layout is new, or values are still wrong, `agent.py` (an AI agent with shell, file and image tools) takes over.
- The watcher commits `report.json` (assignment ID and whole-dollar values), `extract.txt` (the script used) and this
  file, then submits the commit permalink. It retries while the chart is open.

Credentials are GitHub Actions secrets and are never committed. Offline test: `python selftest/run.py`.
