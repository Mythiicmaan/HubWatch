# HubWatch

**A port registry and health watchdog for personal apps self-hosted on a Windows PC.**
It stops new apps from colliding on a port, and it tells you when an app didn't come back after a reboot.

| | |
|---|---|
| **What it does** | Keeps a registry of self-hosted apps and allocates free ports from 8700-8799. Every 2 minutes it checks each app's scheduled task, TCP port, HTTP health URL and tray process. It emails once when an app has been down for 10 minutes and once when it recovers, and serves a read-only, phone-friendly status page. |
| **Why** | It was built for one always-on home desktop that runs a few personal web apps, nightly jobs and tray tools, all reached from a phone over Tailscale. After a Windows Update reboot, an app that failed to start used to go unnoticed until someone needed it, and every new app meant guessing a free port. |
| **Stack** | Python 3.14 standard library (`http.server`, `urllib`, `smtplib`, `tomllib`, `argparse`, `threading`), plus [psutil](https://pypi.org/project/psutil/) and [keyring](https://pypi.org/project/keyring/). PowerShell handles the per-user install and the Task Scheduler entry. It runs without admin rights. |
| **How it's tested** | About 250 pytest tests run on fake data only. PowerShell, sockets, HTTP, psutil, keyring and SMTP are all mocked, and a guard fixture fails any test that touches the real machine. A smoke test launches the real service process with mocked probes, calls `/health` and `/api/status`, then shuts it down with `hubwatch stop`. The install scripts are checked statically and support `-WhatIf`. |

### Demo (fake data)

`hubwatch demo` serves the status page with built-in fake data. It runs no probes and sends no email:

<img src="docs/demo-status-page.jpg" alt="HubWatch status page on a phone-sized screen: 1 of 5 apps down" width="320">

```text
> hubwatch list
NAME                  KIND  PORT  TASK                              HEALTH                        PROCESS           NOTE
demo-recipes          web   8701  \HubWatchDemo\DemoRecipes         http://127.0.0.1:8701/health  -                 sample
demo-dashboard        web   8702  -                                 -                             -                 sample
demo-backup-verifier  task  -     \HubWatchDemo\DemoBackupVerifier  -                             -                 sample
demo-clipboard-tray   tray  -     -                                 -                             DemoClipTray.exe  sample

> hubwatch add recipes --kind web --port 8705 --health http://127.0.0.1:8705/health
Added recipes (web: port=8705, health_url=http://127.0.0.1:8705/health)

> hubwatch add recipes2 --kind web --port 8701
hubwatch: error: port 8701 is used by both 'demo-recipes' and 'recipes2'

> hubwatch check        # example output from the demo data set
NAME             KIND  STATUS   DETAILS
recipes          web   UP       task: Running; running now; port: 127.0.0.1:8701 accepting connections; health: HTTP 200 in 14 ms
photo-share      web   DOWN     port: 127.0.0.1:8702 refused the connection; health: connection refused
backup-verifier  task  UP       task: Ready; last run succeeded (03:00)
clipboard-tray   tray  UP       process: ClipTray.exe is running
media-indexer    task  UNKNOWN  task: cannot read task: Access is denied.
```

---

## Contents

- [How it works](#how-it-works)
- [Requirements](#requirements)
- [Install](#install)
- [Run](#run)
- [Auto-start](#auto-start)
- [Phone access](#phone-access)
- [Configuration](#configuration)
- [Dependencies](#dependencies)
- [Uninstall / rollback](#uninstall--rollback)
- [Troubleshooting](#troubleshooting)
- [Development](#development)
- [Security and privacy](#security-and-privacy)
- [HUMAN-STEPS](#human-steps)

## How it works

```text
  apps.toml ──► every 120 s ──► probes ─────────────────────────────► watchdog ──► email (Gmail SMTP)
  (registry)                    • scheduled task: one PowerShell        • 5 min grace after logon
                                  Get-ScheduledTask(Info) call          • alert after 10 min down
                                • TCP connect 127.0.0.1:port            • 1 recovery mail
                                • HTTP GET health URL (3 s)
                                • process present (tray apps)  ───────► status page 127.0.0.1:8712
                                                                         (/  /api/status  /health)
```

- **App kinds.** A `web` app is a server on a port, optionally started by a scheduled task. A `task`
  app is a scheduled job such as a nightly backup verifier. A `tray` app is a process that should
  always be running. Every check that fits the app's registered fields runs.
- **Statuses.** Each app is `up`, `down` or `unknown`. `unknown` means the probe itself could not
  run, for example because PowerShell failed; it never triggers an alert.
- **Grace period.** For 5 minutes after the service starts (at logon), failures show as `starting`.
  The 10-minute down clock starts when the grace period ends.
- **Alerts.** Apps that cross the 10-minute threshold in the same cycle share one email. If a send
  fails, it is retried on the next cycle. When an app that triggered an alert comes back, one
  recovery email follows.
- **Restarts.** Alert state (`state.json`) survives crashes, upgrades and reboots, so a restart
  never repeats a DOWN email or swallows the RECOVERED one.
- **Sample apps.** The registry starts with fake `demo-*` apps marked `sample = true`. They are
  shown but never alert. Remove them with `hubwatch remove --samples`.

Design decisions and the preflight research behind them are in [DECISIONS.md](DECISIONS.md); the
milestones are in [PLAN.md](PLAN.md).

## Requirements

- Windows 10/11, a normal (non-admin) user account.
- Python 3.14 with the `py` launcher (python.org installer, per-user is fine).
- Optional: a Gmail account with an [app password](https://support.google.com/accounts/answer/185833)
  for alerts, and Tailscale for phone access.

## Install

From a **normal** (not "Run as administrator") PowerShell window in the repo folder:

```powershell
.\install.ps1 -WhatIf      # preview every change
.\install.ps1 -StartNow    # install and start right away
```

`install.ps1` does the following, all per-user:

1. Creates a venv in `%LOCALAPPDATA%\HubWatch\runtime\venv` with `py -3.14` and installs the pinned
   `requirements.txt` (wheels only).
2. Copies the `hubwatch` package to `%LOCALAPPDATA%\HubWatch\runtime\app`, so the repo can be moved
   afterwards.
3. Adds a `hubwatch` command: a `.cmd` shim in `%LOCALAPPDATA%\HubWatch\bin` on your user PATH.
4. Creates `config.toml` and `apps.toml` in `%LOCALAPPDATA%\HubWatch` if they are missing.
5. Registers the logon task described in [Auto-start](#auto-start).

Running it again upgrades in place: it stops the service, refreshes the code and keeps your data.
Then work through [HUMAN-STEPS](#human-steps).

## Run

```text
hubwatch init                 create config.toml / apps.toml if missing, show their location
hubwatch paths                show where files live
hubwatch port next            lowest port in 8700-8799 that is not registered and not listening
hubwatch add NAME --kind web|task|tray [--port N|next] [--task NAME] [--health URL] [--process EXE]
hubwatch list [--json]        list registered apps
hubwatch remove NAME          unregister an app       (hubwatch remove --samples: drop the demo apps)
hubwatch check [NAME] [--json]  probe once and print; exit code 1 if a non-sample app is down
hubwatch test-email           send a test email using config.toml and the keyring password
hubwatch serve [--quiet]      run the watchdog + status page (what the logon task runs)
hubwatch stop                 ask the running service to stop
hubwatch demo [--port N]      status page with fake data
```

Exit codes: `0` OK, `1` a problem was found (an app is down, no free port, the send failed),
`2` usage or config error, `3` another HubWatch is already running.

`hubwatch add` and `hubwatch remove` take effect on the service's next cycle; no restart is needed.

## Auto-start

`install.ps1` registers a Task Scheduler task named **HubWatch** that:

- starts at **your logon**, not at boot. Nothing runs before you sign in, and it runs as you with
  limited (non-admin) rights;
- runs `pythonw.exe -m hubwatch serve --quiet` (no console window; logs go to the log file);
- uses **IgnoreNew**, so a second instance is never started while one is running. HubWatch also
  holds its own single-instance lock;
- **restarts on failure up to 3 times, 1 minute apart**, and has no execution time limit.

If Windows refuses to register the task, the installer falls back to a launcher in your Startup
folder. That launcher also starts at logon but does not restart on failure.

Tip: for apps to come back after an overnight Windows Update reboot, someone has to sign in. The
"Use my sign-in info to automatically finish setting up after an update" option (Settings →
Accounts → Sign-in options) handles that case.

## Phone access

The status page listens on `127.0.0.1:8712` only. To reach it from your phone, use
**`tailscale serve`**, which publishes it to your private tailnet and nowhere else. Never use
Funnel, router port forwarding, UPnP or a tunnel service.

On the PC, in a normal terminal:

```powershell
tailscale serve --bg --https=8712 http://127.0.0.1:8712
tailscale serve status          # shows the URL, e.g. https://your-pc.your-tailnet.ts.net:8712/
```

On the phone, with the Tailscale app connected, open that URL and add it to the home screen. The
page refreshes every minute and has no buttons that change anything.

To turn it off: `tailscale serve --https=8712 off`. `uninstall.ps1` prints this command for you.

## Configuration

`%LOCALAPPDATA%\HubWatch\config.toml` (created on first run):

```toml
[watch]
interval_seconds = 120        # how often every app is checked
grace_seconds = 300           # after the service starts (at logon), failures show as "starting"
alert_after_seconds = 600     # an app must be down this long before an email goes out
probe_timeout_seconds = 3     # TCP and HTTP health-check timeout

[status_page]
port = 8712                   # always bound to 127.0.0.1

[email]
enabled = true
smtp_host = "smtp.gmail.com"
smtp_port = 587
sender = "you@example.com"
recipient = "you@example.com"
keyring_service = "homeapps-smtp"   # password = keyring.get_password(keyring_service, sender)
```

`%LOCALAPPDATA%\HubWatch\apps.toml` (managed by `hubwatch add/remove`, but hand edits work too):

```toml
[[app]]
name = "recipes"
kind = "web"
port = 8703
task = "\\MyApps\\Recipes"
health_url = "http://127.0.0.1:8703/health"
```

Restart the service after editing `config.toml` (`hubwatch stop`, then
`Start-ScheduledTask -TaskName HubWatch`). Edits to `apps.toml` are picked up on the next cycle.

## Dependencies

Everything not listed here comes from the Python standard library. All versions are pinned in
`requirements.txt` and `requirements-dev.txt`.

| Package | Version | Why it is here |
|---|---|---|
| psutil | 7.2.2 | Lists listening TCP ports for `port next` and running process names for tray apps, without admin. |
| keyring | 25.7.0 | Reads the SMTP app password from Windows Credential Manager, so no secret is ever stored in a file. |
| pywin32-ctypes | 0.2.3 | keyring dependency: the Credential Manager API through `ctypes` (no compiled pywin32 needed). |
| jaraco.classes, jaraco.context, jaraco.functools, more-itertools | 3.4.0, 6.1.2, 4.6.0, 11.2.1 | keyring's own small utility dependencies. |
| pytest | 9.2.0 | Test runner (development only). Its dependencies colorama, iniconfig, packaging, pluggy and Pygments are pinned too. |

No binaries are downloaded outside of pip, and pip installs wheels only.

## Uninstall / rollback

From a normal PowerShell in the repo folder:

```powershell
.\uninstall.ps1 -WhatIf        # preview
.\uninstall.ps1 -KeepData      # remove the program, keep config.toml / apps.toml / logs
.\uninstall.ps1                # remove everything
```

The script stops HubWatch and removes the logon task, any Startup-folder launcher, the PATH entry and
shim, the runtime venv, and (unless `-KeepData`) `%LOCALAPPDATA%\HubWatch`. HubWatch never creates
firewall rules, but the script removes any named `HubWatch*` as a safety net. It does **not** touch:

- the `tailscale serve` mapping (it prints the `off` command instead);
- the shared keyring entry `homeapps-smtp`, which other apps may use.

To **roll back** to an earlier version: check out the earlier commit and run `.\install.ps1` again.
Your data is kept.

## Troubleshooting

| Symptom | What to do |
|---|---|
| `hubwatch` is not recognized | Open a **new** terminal (PATH changes only reach new ones). Check that your user PATH contains `%LOCALAPPDATA%\HubWatch\bin`. |
| "running scripts is disabled on this system" | Run `powershell -ExecutionPolicy Bypass -File .\install.ps1 -WhatIf`, which bypasses the policy for that process only. If the repo came from a zip, run `Unblock-File .\install.ps1, .\uninstall.ps1`. |
| Task shows "not found (or not readable by this user)" | Check the name, including its folder (`\MyApps\Backup`). Tasks created from an elevated prompt or that run as another account (for example a dedicated service account) are usually invisible to a standard user. For a web app, the simplest fix is to drop the task check and rely on port + health: `hubwatch remove NAME`, then `hubwatch add NAME` again without `--task`. |
| Task check shows `unknown` | PowerShell could not be run or returned an error. The reason is in the card and in the log. Other checks still run, and `unknown` never alerts. |
| Health check: certificate error | Point `health_url` at the plain `http://127.0.0.1:<port>/...` endpoint. Local self-signed certificates are not trusted. |
| Status page does not load | Check the log: `%LOCALAPPDATA%\HubWatch\logs\hubwatch.log`. "cannot bind" means another program has the port, so change `[status_page] port`. Check whether the task is running with `Get-ScheduledTask HubWatch \| Get-ScheduledTaskInfo`. |
| No alert emails | The status page shows a banner when sending fails. Run `hubwatch test-email`. Gmail needs an **app password** (2-Step Verification on), and the keyring entry must be under the exact `sender` address. |
| "another HubWatch service is running" | Expected: only one instance is allowed. Use `hubwatch stop` first. |
| Restart the service | `hubwatch stop`, then `Start-ScheduledTask -TaskName HubWatch`. |

Note: Task Scheduler's restart-on-failure covers the task failing to *start*. HubWatch's own
resilience covers the rest: a crashing check cycle is logged and retried, and a busy status port is
retried every cycle while watching continues.

## Development

```powershell
py -3.14 -m venv .venv
.venv\Scripts\python -m pip install -r requirements-dev.txt
.venv\Scripts\python -m pytest              # all tests, fake data only
.venv\Scripts\python -m hubwatch demo       # look at the status page
```

`HUBWATCH_HOME` overrides the data folder, which is handy for experiments
(`$env:HUBWATCH_HOME = "$env:TEMP\hubwatch-dev"`).

```text
hubwatch/
  cli.py        argparse commands
  config.py     config.toml defaults + validation
  registry.py   apps.toml model, validation, TOML writer, sample apps
  ports.py      port allocation (psutil, with connect-probe fallback)
  probes.py     scheduled task / TCP / HTTP / process checks
  watchdog.py   grace, down clock, alert + recovery decisions, snapshot
  alerts.py     Gmail SMTP (STARTTLS) with keyring password
  web.py        read-only status page server and HTML
  service.py    serve loop, logging, stop file, demo
  lock.py       single-instance lock
tests/          pytest suite (+ smoke_runner.py for the process-level smoke test)
install.ps1     per-user install      uninstall.ps1   per-user removal
```

## Security and privacy

- **Loopback only.** The status page binds `127.0.0.1` with an exclusive bind, and the host is not
  configurable. Phone access goes through `tailscale serve` only.
- **Read-only page.** It answers GET and HEAD only, with no JavaScript, no external assets and a
  strict Content-Security-Policy. Every value is HTML-escaped.
- **No admin.** Install, run and uninstall are per-user. HubWatch creates no firewall rules and
  never elevates.
- **Secrets.** The SMTP password lives only in Windows Credential Manager (through keyring). It is
  never written to config or logs, and keyring isn't touched at all when email is disabled.
- **No command injection.** Scheduled-task names reach PowerShell as JSON in an environment
  variable, never inside the command text. The PowerShell script itself is read-only.
- **Data stays out of the repo.** Config, registry and logs live in `%LOCALAPPDATA%\HubWatch`.
  `.gitignore` blocks data, logs, databases, `.env`, config and `apps.toml`.

## HUMAN-STEPS

The build was done unattended and never ran the installer, Task Scheduler, Tailscale or anything
elevated, and it never queried this PC's real tasks, ports or processes. These steps are yours. Run
everything from a **normal** (non-admin) PowerShell.

- [ ] **1. Dry-run, then install.** In the repo folder, run `.\install.ps1 -WhatIf`, read the
      list, then run `.\install.ps1 -StartNow`. Open a new terminal and run `hubwatch paths`.
- [ ] **2. Set sender and recipient.** Edit `%LOCALAPPDATA%\HubWatch\config.toml` → `[email]`
      `sender` and `recipient`. To run without email for now, set `enabled = false`.
- [ ] **3. Check whether the shared SMTP password already exists.** In this step and the next,
      replace `you@example.com` with your `sender` address. This prints `set` or `missing`,
      never the password:
      ```powershell
      & "$env:LOCALAPPDATA\HubWatch\runtime\venv\Scripts\python.exe" -c "import keyring; print('set' if keyring.get_password('homeapps-smtp', 'you@example.com') else 'missing')"
      ```
      You can also look in Credential Manager → Windows Credentials → Generic Credentials for
      `homeapps-smtp`.
- [ ] **4. If it is missing, set it** to a Gmail **app password** (Google Account → Security →
      2-Step Verification → App passwords). You will be prompted and nothing is echoed:
      ```powershell
      & "$env:LOCALAPPDATA\HubWatch\runtime\venv\Scripts\python.exe" -m keyring set homeapps-smtp you@example.com
      ```
- [ ] **5. Test email:** run `hubwatch test-email` and confirm the message arrives.
- [ ] **6. Remove the fake sample apps:** `hubwatch remove --samples`
- [ ] **7. Register your existing apps.** Use `hubwatch port next` for new apps; for apps
      already running, use the port they already have:
      ```powershell
      # Web app started by a scheduled task, with a health endpoint
      hubwatch add recipes --kind web --port 8703 --task "\MyApps\Recipes" --health http://127.0.0.1:8703/health

      # Task-only app, e.g. a nightly backup verifier (alerts if its last result is a failure)
      hubwatch add backup-verifier --kind task --task "\MyApps\NightlyBackupVerifier"

      # Tray app: must have a running process (the task that launches it is optional)
      hubwatch add clip-tray --kind tray --process ClipTray.exe --task "\MyApps\ClipTray"
      ```
      Task names must match Task Scheduler, including the folder. To list yours, run
      `Get-ScheduledTask -TaskPath "\MyApps\" | Select-Object TaskPath, TaskName`.
- [ ] **8. Run `hubwatch check`** and confirm every app reads correctly. Anything showing
      "not found (or not readable by this user)" needs fixing now, not after an alert.
- [ ] **9. Verify the flagged facts on this PC** (see DECISIONS.md F1 and F2). For one of your own
      tasks, run:
      ```powershell
      Get-ScheduledTask -TaskName "YourTaskName" | Get-ScheduledTaskInfo | Select-Object TaskName, LastRunTime, LastTaskResult
      (Get-ScheduledTask -TaskName "YourTaskName").State
      ```
      Values should print with no "Access is denied" error. Then run `hubwatch port next`; it
      should print a port with no warning about psutil falling back to connect probes.
- [ ] **10. Phone access:** follow [Phone access](#phone-access). HTTPS needs MagicDNS and HTTPS
      certificates enabled for your tailnet in the Tailscale admin console. If your Tailscale
      version rejects `--https=8712`, check `tailscale serve --help`. You can use
      `--https=443` instead if nothing else is served on 443. Do **not** use Funnel.
- [ ] **11. Reboot test:** reboot, sign in, wait 5-6 minutes, then open the status page on your
      phone. `Get-ScheduledTask HubWatch | Get-ScheduledTaskInfo` should show it running
      (`LastTaskResult` 0x41301 = 267009).
- [ ] **12. Alert test (optional):** stop one of your apps for more than 10 minutes (after the
      grace period). You should get one DOWN email, and one RECOVERED email after restarting it.
- [ ] **13. Before making the repo public:**
      - pick a license;
      - check the identity on your commits with `git log --format="%an <%ae>"` (consider a GitHub
        no-reply address);
      - decide whether `PROMPT.md` and `.claude/` (left untracked) belong in the repo;
      - review `DECISIONS.md`.

## License

MIT. See [LICENSE](LICENSE).
