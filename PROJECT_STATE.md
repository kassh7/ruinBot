# ruinBot project state

## Tracker binding
- Instance: https://smackdog.kas.sh
- Repository identity: https://github.com/kassh7/ruinBot
- Separate ruinBot project: 3; manual Kanban view: 12.
- Backlog: 9 (default); Ready: 12; In progress: 10; To verify: 13; Done: 11 (done bucket).
- Shared labels: bug 1, feature 2, polish 3, proposal 4.
- Behavior changes remain To verify with done=false until explicit user acceptance. No pushing/deploying without authorization.

## Current work
- 2026-11-30: Vikunja task 36, shared named elapsed timers with reset history/statistics. Implemented; To verify, done=false, awaiting explicit user acceptance.
- Requirements: multiple independent guild timers; manual reset; persistent reset history; average/min/max completed intervals, reset count and current elapsed time. The initial interval begins when a timer is created.
- Commands: `/timer indit nev:…`, `/timer nullaz nev:…`, `/timer allapot nev:…`, `/timer lista oldal:1`, `/timer torles nev:… megerosites:True`.
- Storage: `usr/timers.sqlite3`, separate from existing game/office data. All server members can start/reset/read; deletion requires creator or Manage Server and explicit confirmation.
- Changed files: `cogs/timers.py`, `utils/timers.py`, `tests/test_timers.py`, `README.md`, `AGENTS.md`, `PROJECT_STATE.md`. User requested a local commit; user will push. No deployment or live acceptance yet. Commit reference is recorded in Vikunja task 36 after check-in.
- Verification: Python 3.12 `.venv/Scripts/python.exe -m unittest discover -s tests` passed all 100 tests (15 new timer tests). `git diff --check` passed. Tests cover interval arithmetic, restart persistence, atomic reset rollback/concurrency, guild isolation, normalization/uniqueness, pagination/autocomplete, deletion permissions/confirmation, mention safety and guild-only slash registration.
- Windows sandbox blocked asyncio's local socket-pair initialization; the full suite passed outside the sandbox. No live Discord acceptance yet. Restart/slash sync is needed before the commands appear in Discord.
- Pending tracker sync: none.

## Reset response correction
- User reported the redundant `Mostani széria: 0 mp` immediately after resetting. Reset responses now show the completed interval and updated statistics, with no current-streak field or snapshot footer. `/timer allapot` retains the current streak.
- Updated `cogs/timers.py` and the existing command regression test in `tests/test_timers.py`. All 15 timer tests passed, including reset response contents and retained current streak in status. `git diff --check` passed. Local follow-up commit follows the established check-in preference; user handles pushing. Still awaiting user acceptance in task 36, To verify.
