# runner (`ttw-run`)

One command that runs the toolkit's periodic work: the steps that are due, in a fixed
order, behind an opsec gate, one run at a time, with a record of what each step did.
The collectors keep time series (Bluesky engagement, Telegram views and edits, hosting
changes, tracked pages) that only mean something when they are read again and again;
this is what reads them again.

## Install

From the repo root:

```bash
uv sync --all-packages
uv run ttw-run --help
```

## Usage

```
ttw-run steps                                  the schedule: every step, interval, state, last outcome
ttw-run set <step> [--every 6h] [--enable|--disable] [--arg since=48h]
ttw-run gate [fail|warn|off]                   show or set the opsec gate policy
ttw-run due [--dry-run]                        run what is due (the scheduler calls this)
ttw-run now <step> ... | --all                 run named steps, or every enabled step, now
ttw-run history [--limit 10]                   recent runs with what each step did
ttw-run launchd [--every 30m] [--write FILE]   print or write a LaunchAgent plist
```

### The steps

A run executes these in order. Network steps come first so the local ones (index,
manifest, digests) see the fresh data. Each is the same call the tool's own CLI makes.

| step | kind | default | what it does |
| --- | --- | --- | --- |
| `archiver-due` | network | 1h | capture every tracked URL whose own interval has elapsed, and diff it |
| `watch-run` | network | 6h | poll the official sources that are due; capture new items, match alert rules |
| `bsky-pull` | network | 1h | pull posts for every Bluesky term and account (`since=24h`) |
| `bsky-snapshot` | network | 6h | re-read engagement for Bluesky posts of the last days (`days=7`) |
| `telegram-pull` | network | 1h | read every watched Telegram channel's preview (`since=24h`) |
| `reddit-run` | network | 6h | snapshot the tracked Reddit threads that are due; skipped without research credentials |
| `domain-run` | network | 1d | RDAP, DNS, networks and certificates for every domain under watch (`ct=1`) |
| `search-index` | local | 1h | index new and changed documents for full-text search |
| `evidence-warc-sync` | local | 1d | backfill WARC records for captures that lack one |
| `evidence-manifest` | local | 1d | write today's sha256 manifest |
| `bsky-digest` | local | 1d | write the Bluesky digest (`since=24h`); skipped while the watchlist is empty |
| `telegram-digest` | local | 1d | write the Telegram digest (`since=24h`); skipped while the watchlist is empty |
| `watch-digest` | local | 1d | write the official sources digest (`since=24h`) |
| `domain-report` | local | 1d | write the domain intel report; skipped with no domains under watch |
| `daily-brief` | local | 1d | write the cross-tool brief for everything since the last one (`since=last`): signals, collection problems, counts |

The interval, the on/off state and the arguments of every step are the operator's:
`ttw-run set bsky-pull --every 30m --arg since=6h`, `ttw-run set reddit-run --disable`.
They are stored in `runner_steps` and survive upgrades; a new step added by a later
version arrives with its defaults. A step is due when it is on and its interval has
elapsed since it last started. The archiver, the official sources and Reddit also keep
their own per-item intervals: the step runs often, and each run touches only the items
that are themselves due.

Trusted timestamps (`ttw-evidence timestamp`) are not a step: they talk to a timestamp
authority and are worth a deliberate command after the day's manifest is final.

### The opsec gate

Before the first network step of a run, the runner runs `ttw-domain opsec check` once
(see the domain-intel README): the egress address from two services, its network, the
local resolvers, graded against `TTW_OPSEC_EXPECT` and `TTW_OPSEC_FORBID`.

- `fail` (the default): a failing check holds every network step back. A machine that
  is offline fails the check, since neither service answers, so nothing is attempted.
- `warn`: a warning holds them back too. Use this once `TTW_OPSEC_EXPECT` is set and the
  check passes cleanly on your exit; until then every run would be held back, because
  an unset expectation is a warning.
- `off`: no check.

The expectations are read from the environment or the repo's `.env`, and they are read
the same way wherever a run starts: `ttw-run`, the web app's Schedule page and the
connector. A run started from the app is held back by the same check as a scheduled one.

Held-back steps are recorded as skipped and stay due, so the next run tries again. The
local steps run regardless. If the check itself breaks, that counts as a failure. A run
with only local steps does not run the check. Every check is stored with its captures
by domain-intel, so the state of the exit at the time of each collection run is on the
record.

### Runs and history

A run that finds nothing due does nothing and leaves no row. Otherwise `runner_runs`
gets one row (trigger, times, the gate's verdict, counts) and `runner_step_runs` one row
per step: `ok` with the tool's one-line result, `failed` with the exception, `skipped`
with the reason. A step that fails does not stop the run, and it waits for its next
interval rather than retrying on every tick. `ttw-run history` prints both.

Only one run at a time per data directory: the runner takes a file lock
(`data/runner.lock`) for the duration, and a second `ttw-run due` or `now` that starts
meanwhile exits with status 3 and "another run is in progress". That keeps the per-host
rate limits honest, since each process keeps its own limiter. The web app's jobs are a
separate process: avoid starting a long pull there while a scheduled run is going.

### Scheduling it

`ttw-run launchd` prints a LaunchAgent plist (label `com.sovereignedge.ttw-run`) that
runs `uv --directory <repo> run ttw-run due` every 30 minutes, logs to `data/runner.log`
and sets `TTW_DATA_DIR`. `--every` changes the interval, `--write FILE` writes the file.
The command installs nothing; it ends with the commands to load, start, check and remove
the agent, and the cron line for Linux:

```bash
uv run ttw-run launchd --every 30m --write ~/Library/LaunchAgents/com.sovereignedge.ttw-run.plist
launchctl bootstrap gui/$(id -u) ~/Library/LaunchAgents/com.sovereignedge.ttw-run.plist
```

launchd starts jobs with an almost empty environment, so `ttw-run` reads the repo's
`.env` itself (keys that are not already set; values are never printed), as do the web
app and the connector. Put the opsec expectations and any research credentials there. A
quoted value may be followed by a comment. An agent only runs while you are logged in,
and a laptop that sleeps runs the missed interval once on wake.

A step's interval is measured from the start of the run that last executed it, with a
little slack (a twentieth of the interval, five minutes at most). A scheduler never
fires at exactly the same second, and without the slack an hourly step on a 30 minute
tick would miss every other turn by a few seconds and run every 90 minutes.

`ttw-run due` and `ttw-run now` exit 0 after a clean run, 3 when another run holds the
lock, and 4 when the run finished but a step failed, the opsec gate held the network
steps back, or `TTW_OFFLINE` made the run skip them.

With `TTW_OFFLINE=1` a run skips every network step with "skipped: TTW_OFFLINE is set"
and does not run the opsec check; the steps stay due, the local steps run, and the
daily brief lists the runs that collected nothing because of it.

## Python API

```python
from ttw_runner.core import Runner, render_run

runner = Runner()  # opens data/ttw.db, applies migrations, seeds the schedule
runner.steps()  # list of dicts: name, every, enabled, network, args, due, last_*
runner.set("bsky-pull", every_seconds=1800, args={"since": "6h"})
runner.set_gate("warn")
result = runner.run(trigger="schedule")  # what is due; RunResult
result = runner.run(["telegram-pull", "search-index"])  # named steps
result = runner.run(force=True)  # every enabled step
print(render_run(result))
runner.runs(10), runner.step_runs(result.run_id)
```

`Runner(conn=None, data_dir=None, now=None, fetcher=None, registry=None, env=None,
gate=default_gate)` accepts a step registry and a gate function for tests.
`ttw_runner.steps.REGISTRY` is the shipped list; a step is a name, a tool, an interval,
a network flag and a function taking a `StepContext`.

## Tests

```bash
uv run pytest tools/runner
```

All tests run offline. A fake registry covers the schedule (defaults, changes that
persist, due computation as the clock advances), the run (order, a failing step, a
skipped one, named and forced runs, nothing due), every gate policy including a check
that raises, and the lock. The shipped registry runs against an empty database and a
transport that answers 404 to everything, which also shows the default gate failing
closed. The plist is parsed back with plistlib; the env loader and the command line
have their own tests.

## Out of scope

- A daemon. The runner is a command that exits; launchd or cron provides the clock.
- Retrying a failed step within a run, or alerting. `history` and `data/runner.log` are
  the record, and the daily brief lists failed steps and gate holds; wire your own
  notification to the exit status (4) if you want one.
- Installing the LaunchAgent. That changes this Mac's persistent configuration and is
  the operator's step.
