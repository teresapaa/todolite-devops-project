# Demo runbook: feature toggles and rollout (Dec 15)

The operator part of the demo, about 5 minutes. Every step below is also covered by
`tests/test_rollout_rehearsal.py`, which runs the same sequence against the server
over HTTP on every CI run. If that test is green, this script works.

Commands are for PowerShell on Windows. On macOS/Linux use `export VAR=...` and `curl`.

## Before the demo (the day before)

- [ ] `git switch main` and `git pull`. CI on `main` is green.
- [ ] `pytest` passes locally, including `tests/test_rollout_rehearsal.py`.
- [ ] `python seed.py` on the demo laptop. **This drops all tables**, so do it on the
      demo database only, then sign in once with Google and make yourself admin:
      `flask --app app admin set-role you@gmail.com admin`.
- [ ] `flags.json` matches `main`: `git diff --exit-code flags.json` prints nothing.
- [ ] `$env:FLAGS_KILL` is empty: `echo $env:FLAGS_KILL` prints nothing.
- [ ] Two browser windows ready: one signed in as admin, one with
      `http://localhost:5000/healthz`.

## The script

Start the app in terminal 1 with `python app.py`. Run the operator commands in terminal 2.

| # | Say | Run | What the audience sees |
|---|---|---|---|
| 1 | "Every flag has a kill switch and a 0–100 rollout. This is who gets what." | `python flagctl.py status` | Flag table, then one row per demo user with `ON`/`OFF` and the sticky bucket `b=..`. |
| 2 | "Before a rollout we preview it. Nothing is written." | `python flagctl.py plan priority_flag --rollout 70` | `Would turn ON (5)`, `Would turn OFF (0)`, `No file was written.` |
| 3 | "Now apply it. No restart, the server re-reads the file on the next request." | `python flagctl.py set priority_flag --rollout 70` | `priority_flag: {"enabled": true, "rollout": 70}`; refresh `/healthz` → `"rollout": 70`. |
| 4 | "A rollout only adds people. Lowering it by accident is refused." | `python flagctl.py set priority_flag --rollout 20` | `refusing to lower priority_flag from 70% to 20%` and the `plan` hint. File unchanged. |
| 5 | "Something is wrong in production: kill switch." | `python flagctl.py kill priority_flag` | Refresh the admin window: the 🚩 buttons are gone, also for the admin. `/healthz` → `"enabled": false`. |
| 6 | "Back on: exactly the same users as before, nobody is reshuffled." | `python flagctl.py set priority_flag --on` | 🚩 buttons are back. `status` shows the same users ON as in step 3. |
| 7 | "No time for a pull request? Kill it from the environment." | Stop the app, `$env:FLAGS_KILL="priority_flag"; python app.py` | `/healthz` → `"killed": true`. `flags.json` was not edited. |
| 8 | "Did it help? Success and guardrail metrics per variant." | `python flagctl.py report` | H1 and H2 tables, `off` vs `on`. |

## After the demo

```powershell
Remove-Item Env:FLAGS_KILL
git checkout -- flags.json     # demo changes are not a real rollout; real ones go through a PR
```

## If something goes wrong on stage

| Symptom | Check | Fix |
|---|---|---|
| A flag is OFF for everyone, nothing in `status` explains it | `echo $env:FLAGS_KILL`, then `/healthz` → `"killed": true` | `Remove-Item Env:FLAGS_KILL`, restart the app |
| `status` shows `INVALID` or `server uses ..%` | Someone hand-edited `flags.json` | `git checkout -- flags.json`; the server picks it up on the next request |
| All flags OFF and the log says `flags.json unreadable` | Broken JSON. The app fails closed, so pages still load | Same: `git checkout -- flags.json` |
| `set` refuses to lower a rollout | Working as intended | Run `plan` first; only use `--allow-shrink` if you really mean to remove users |
| Admin does not see a feature | The kill switch beats the admin bypass | `python flagctl.py set <flag> --on` |

`/healthz` and `flagctl status` show the values the server actually uses. A rollout
of `150` in the file is shown and served as `100%`, and `"abc"` as `0%`.
