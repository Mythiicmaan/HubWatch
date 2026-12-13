# HubWatch build plan

One milestone at a time; each ends with its tests passing and a git commit.
Stretch work starts only after every MVP test passes.

## M0. Preflight and scaffolding

- Research the flagged facts and record the findings and design changes in DECISIONS.md.
- Add `.gitignore`, `pyproject.toml` (metadata and pytest config), and pinned `requirements.txt` /
  `requirements-dev.txt`.

**Acceptance:** the venv is created with `py -3.14 -m venv .venv`, the dependencies install from
the pinned files, and DECISIONS.md covers F1-F3.

## M1. Paths, config, registry, basic CLI

- Resolve the data dir from `%LOCALAPPDATA%` at runtime, with a `HUBWATCH_HOME` override.
- `config.toml` is created on first use with defaults. Its `[email]` section is exactly as specified:
  `enabled = true`, `smtp.gmail.com:587`, sender, recipient, `keyring_service = "homeapps-smtp"`.
- `apps.toml` is seeded with fake `demo-*` sample apps (`sample = true`).
- CLI commands: `init`, `paths`, `port next`, `add`, `list`, `remove` (and `remove --samples`).

**Acceptance (tests):**
- [x] Config defaults are written and read back; bad values give a clear error.
- [x] Registry round-trips through the TOML writer and `tomllib`; validation runs per kind
      (web: port or health URL; task: task name; tray: process).
- [x] Duplicate names (case-insensitive) and port clashes are rejected.
- [x] `port next` returns the lowest port in 8700-8799 that is not registered, not LISTENing
      (psutil mocked) and not the status-page port; it falls back to connect probes when psutil
      raises; it exits non-zero when the range is full.
- [x] `add --port next` assigns that port.

## M2. Probes and `hubwatch check`

- Scheduled tasks: one `powershell.exe -NoProfile -NonInteractive -EncodedCommand` call per cycle
  running `Get-ScheduledTask` + `Get-ScheduledTaskInfo`, with the names passed as JSON in an env
  var. No elevation and a timeout.
- TCP connect to `127.0.0.1:port`, HTTP GET of the health URL (3 s timeout, no proxy), and
  process presence via psutil.
- Per-check results are `up` / `down` / `unknown`, aggregated per app. `check` prints a table
  (or `--json`) and exits 1 if any non-sample app is down.

**Acceptance (tests; subprocess, socket, urllib and psutil all mocked):**
- [x] Task results: success, running, never-run, failure codes, disabled, not found,
      PowerShell missing, timeout, bad JSON.
- [x] Port open, refused and timeout; HTTP 200, 500, timeout and refused; process found or
      missing, with or without `.exe`.
- [x] Aggregation and exit codes.

## M3. Watchdog loop and email alerts

- The cycle runs every `interval_seconds` (120). Grace is 300 s from service start. An app must be
  down continuously for 600 s before an alert; there is one recovery email per alert; sample apps
  never alert.
- Gmail SMTP uses STARTTLS. The password comes from
  `keyring.get_password(keyring_service, sender)` and is never logged. When email is disabled,
  keyring is never called.

**Acceptance (tests with a fake clock, fake prober and fake SMTP):**
- [x] No alert during grace; the alert goes out 10 minutes after grace or after the first
      failure, whichever is later.
- [x] The alert is sent once and retried if the send fails; recovery is sent once and only
      after an alert.
- [x] Unknown status never alerts; sample apps never alert.
- [x] Disabled email: keyring is never called. Missing password: no send, warning
      logged. The password never appears in logs.

## M4. Status page, `serve`, single instance, smoke test

- A `ThreadingHTTPServer` on `127.0.0.1:<status_page.port>` (default 8712, configurable)
  serves the mobile HTML page at `/`, JSON at `/api/status` and liveness at `/health`. It answers
  GET/HEAD only, sends strict headers, uses no external assets and HTML-escapes everything.
- `serve` = rotating log + single-instance lock + watchdog loop + status page + stop file +
  Ctrl+C/Ctrl+Break handling. `hubwatch stop`. `hubwatch demo` serves a page with fake data.

**Acceptance:**
- [x] Unit tests: page rendering and escaping, JSON shape, `/health` (ok and stale), 404,
      non-loopback bind impossible, lock exclusivity.
- [x] The smoke test starts `serve` in a subprocess with mocked probes and a temp data dir,
      polls `/health`, checks `/api/status`, stops it via `hubwatch stop` and asserts it exits
      and leaves no process running (it is killed after a timeout if needed).

## M5. Install / uninstall scripts and README

- `install.ps1` (`-WhatIf`, per-user, refuses to run elevated): venv, pinned requirements,
  runtime copy, PATH shim, `hubwatch init`, a logon task (IgnoreNew, restart 3x at 1-minute
  intervals, no execution time limit, limited run level), Startup-folder fallback, optional
  `-StartNow`.
- `uninstall.ps1` (`-WhatIf`, `-KeepData`): stops the service, then removes the task, the
  Startup entry, the PATH shim and its PATH entry, any `HubWatch*` firewall rules, the runtime
  and the data (unless `-KeepData`). It prints the `tailscale serve ... off` command.
- README: portfolio summary, fake-data demo, install, run, auto-start, phone access,
  uninstall/rollback, troubleshooting, and HUMAN-STEPS (keyring check/set, `tailscale serve`,
  three example `hubwatch add` commands, fact verification).

**Acceptance (tests):**
- [x] Static script checks: `SupportsShouldProcess`, IgnoreNew, a restart count of 3 at a 1-minute
      interval, `-KeepData`, the `tailscale serve` hint, and no hardcoded user or profile paths.
- [x] Hygiene test: no personal paths or real email addresses in tracked text files.
- [x] The README contains every required section.

## Stretch (only if all MVP tests pass)

- [ ] S1: a status-page "phone link" hint read from `tailscale serve status --json`, parsed
  tolerantly and tested on a fixture. **Not done:** the format is undocumented and the build
  cannot run `tailscale` (DECISIONS D13b).
- [x] S2: keep down timers and the alert-sent flag across service restarts and reboots
  (`state.json`, DECISIONS D13), so a restart never repeats a DOWN email or loses a RECOVERED one.
