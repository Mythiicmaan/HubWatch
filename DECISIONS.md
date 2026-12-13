# Decisions log

Judgment calls made while building HubWatch, newest at the bottom of each section.
Each entry says what was decided and why. Anything only the owner can verify on the real
machine is repeated as an exact step in README.md -> HUMAN-STEPS.

## Preflight (flagged facts)

### F1. A standard user can read State / LastRunTime / LastTaskResult of their own scheduled tasks

- **Finding:** Microsoft's "Security Contexts for Running Tasks" page says a task's creator can
  read, update, delete and run it by default, and that members of the Users group can only
  read, update, delete and run tasks *they created*. The same page says a non-admin can register a
  task under their own account (interactive or S4U logon type) without a password, but cannot
  register one with the highest run level.
  https://learn.microsoft.com/en-us/windows/win32/taskschd/security-contexts-for-running-tasks
- **Not found:** a page that states this for `Get-ScheduledTaskInfo` specifically. Run-time info
  is part of the registered task, so read access to the task should cover it, but this is inferred.
- **Conclusion:** probably true for tasks the user created. It is probably **false** for tasks
  created from an elevated prompt or by another account. Those may be invisible to
  `Get-ScheduledTask` and look like "not found".
- **Design so it still works if false:**
  - All task names go to **one** non-elevated `powershell.exe` call per cycle. Names travel in an
    environment variable as JSON, never interpolated into the command.
  - Any PowerShell failure (missing, timeout, bad JSON, access denied) makes the *task check*
    `unknown`. An unknown check never raises an alert, and the port, health and process checks
    for the same app still run.
  - A task that isn't found counts as **down**, with the detail "not found or not readable by this
    user". A registered task that disappears is a real failure, and HUMAN-STEPS says to run
    `hubwatch check <name>` right after registering so an unreadable task shows up on day one.
- **HUMAN-STEPS:** run the exact non-elevated PowerShell command for one of your own tasks.

### F2. psutil can list listening TCP ports on Windows without admin

- **Finding:** in psutil 7.2.2 (the pinned version), the docstring for `psutil.net_connections()`
  says "On macOS this function requires root privileges" and, more generally, "In case of
  limited privileges 'fd' and 'pid' may be set to -1 and None respectively". The Windows backend
  (`_pswindows.net_connections`) reads the system-wide TCP table, with no privilege check of its
  own. The online docs moved (readthedocs now redirects to another host), so the installed
  source was used as the primary reference.
- **Conclusion:** true. Without admin, the PID of other users' sockets may be `None`. HubWatch
  only needs the local port and the `LISTEN` status, so it never looks at the PID.
- **Design so it still works if false:** if `net_connections` raises (`psutil.Error` or
  `OSError`), `hubwatch port next` falls back to a short TCP connect to `127.0.0.1:<port>`
  for each candidate. This catches anything listening on loopback or all interfaces.
- **HUMAN-STEPS:** run `hubwatch port next` once from a normal (non-elevated) terminal.

### F3. `tailscale serve status` output format (stretch only)

- **Finding:** Tailscale's CLI docs say `tailscale serve status --json` exists, and that
  `--json` output stays at v1 for script compatibility. They give no sample schema, and the
  plain-text and JSON forms carry different information. To turn a mapping off, you append `off`
  to the command that turned it on (same flags); `tailscale serve reset` clears the whole serve
  config. https://tailscale.com/kb/1242/tailscale-serve
- **Decision:** the MVP does not parse any `tailscale` output, so the app cannot depend on the
  format. The README gives the exact `tailscale serve` commands for the owner to run, and
  `uninstall.ps1` prints the matching `off` command. The build never runs `tailscale`, because
  repo settings deny it.

### F4 (extra, found during preflight). A standard user can register a logon task for themselves

- **Finding:** same Microsoft page as F1. It works with the user's own account, the
  interactive logon type and the limited (LUA) run level; it does not work with the highest
  run level or a SYSTEM principal. Forum reports of "Access is denied" all used SYSTEM or the
  highest run level.
- **Design:** `install.ps1` registers the task with a logon trigger scoped to the current
  user, `-LogonType Interactive` and `-RunLevel Limited`. If registration still fails, it falls
  back to a per-user Startup-folder launcher, which has no restart-on-failure but still gets the
  single-instance lock. It prints which mode it used.

## Build environment

- **D1. Python 3.14.10 via `py -3.14`.** Every dependency installed from wheels
  (`--only-binary :all:`): psutil 7.2.2 has a Windows wheel that works on 3.14, and keyring and
  its dependencies are pure Python. Nothing needed an alternative.
- **D2. No PowerShell during the build.** The repo's Claude settings deny `powershell*` and
  the prompt bans running `install.ps1`, `schtasks` and `tailscale`. So the `.ps1` scripts are
  checked only by static tests (required switches present, no hardcoded profile paths, `-WhatIf`
  support declared), never executed or parsed by PowerShell. HUMAN-STEPS starts with
  `install.ps1 -WhatIf` so the owner can dry-run them.
- **D3. `PROMPT.md` and `.claude/` are left untracked.** They are build instructions and local
  agent settings, not part of the product, so the owner decides whether they belong in the
  public repo. `.claude/settings.local.json` is git-ignored as requested.

## Design

- **D4. Stdlib first.** Reads use `tomllib`, HTTP probes use `urllib.request`, the status
  page uses `http.server`, mail uses `smtplib` with STARTTLS, and the CLI uses `argparse`.
  Writing `apps.toml` uses a tiny writer: TOML basic strings accept the same escapes that
  `json.dumps` emits, and a round-trip test proves it. That avoids a third runtime dependency
  (`tomli-w`). Runtime dependencies are only `psutil` and `keyring`, plus keyring's pinned
  transitive dependencies.
- **D5. Data location.** Data lives in `%LOCALAPPDATA%\HubWatch`, resolved at runtime and
  never hardcoded. A `HUBWATCH_HOME` environment variable overrides it; every test uses
  this to point at a pytest temp directory, so the build never touches the real data folder.
- **D6. Runtime layout separate from the repo.** `install.ps1` creates
  `%LOCALAPPDATA%\HubWatch\runtime\venv`, copies the `hubwatch` package to
  `...\runtime\app` and points the venv at it with a `.pth` file. That needs no build backend
  and no unpinned `setuptools` download, and the repo can later be moved or deleted.
  `...\bin\hubwatch.cmd` is the PATH shim; it expands `%LOCALAPPDATA%` when it runs.
  `uninstall.ps1 -KeepData` keeps `config.toml`, `apps.toml` and `logs\`, and always removes
  `runtime\` and `bin\`.
- **D7. The status page port is never handed out.** The default status port 8712 sits inside
  the 8700-8799 range, so `port next` skips whatever `status_page.port` is configured to.
  The bind host is fixed to `127.0.0.1` and is not configurable, which makes binding
  anything else impossible rather than a matter of discipline.
- **D8. Grace period.** It is measured from service start, because the logon task starts the
  service at logon. That avoids an extra API for the logon time. While in grace, failures show
  as `starting`, and the 10-minute down clock begins at the later of the first failure and the
  end of grace, so the earliest possible alert is about 15 minutes after logon. A crash-restart
  gets a fresh grace, which only delays alerts.
- **D9. Sample apps.** The seeded registry holds fake `demo-*` apps marked `sample = true`.
  They are probed and displayed but **never alert**: without that, the fake entries would
  page the owner about apps that don't exist. `hubwatch remove --samples` deletes them all.
- **D10. `unknown` is not `down`.** A check that could not run doesn't feed the alert clock.
  Alerting on "can't tell" would turn any PowerShell hiccup into email noise.
- **D11. Alert delivery.** A down alert is marked sent only after the SMTP send succeeds, so a
  failed send is retried next cycle. All apps that cross the threshold in one cycle share one
  email. A recovery email is sent once, only for apps that had a down alert. When
  `[email].enabled = false`, keyring is never imported or called, and alerts are only logged.
- **D12. Stopping.** `hubwatch stop` writes a stop-request file that the service checks every
  second. The smoke test and `uninstall.ps1` use it, and the status page stays strictly
  read-only, with no shutdown endpoint.
- **D13. Alert state is persisted (stretch S2, replaces "in memory only").** After each cycle,
  `state.json` in the data folder records each app's first-failure time and whether a DOWN
  email went out, and it is reloaded at start. A crash-restart, upgrade or reboot therefore
  never repeats a DOWN email or loses the RECOVERED one. This stays safe across reboots with no
  boot-ID check, because the down clock never starts before the new grace period ends. An
  unreadable state file is ignored with a warning.
- **D13b. Stretch S1 not done.** Parsing `tailscale serve status --json` was skipped: the format
  is undocumented (F3), the build may not run `tailscale` to see real output, and a guessed
  parser would be untested against reality.
- **D14. Registry reloaded every cycle.** `hubwatch add` and `hubwatch remove` take effect
  without restarting the service. If `apps.toml` is hand-edited into an invalid state, the
  service logs the error and keeps the last good registry.
- **D15. No proxies for probes.** Health checks use a `urllib` opener with an empty
  `ProxyHandler`, so a system or environment proxy cannot intercept requests to `127.0.0.1`.
- **D16. Windows socket hardening.** The status server turns off `SO_REUSEADDR`, which
  `http.server` enables by default and which on Windows lets another socket bind the same
  port. It sets `SO_EXCLUSIVEADDRUSE` instead.
- **D17. Restart on failure.** The task is configured as specified (3 restarts, 1 minute
  apart), but Task Scheduler's restart applies to the task *failing to run*. A clean exit or an
  in-process error doesn't trigger it, so HubWatch is resilient on its own: a crashing cycle is
  logged and retried, a busy status port is retried every cycle, and the OS releases the file
  lock if the process dies. Documented in the README troubleshooting section.
- **D18. PATH stays unexpanded.** The shim folder goes into the user PATH as the literal
  `%LOCALAPPDATA%\HubWatch\bin`, using an `ExpandString` registry value. The read uses
  `DoNotExpandEnvironmentNames`, so existing `%VAR%` entries are not flattened, and no
  expanded profile path is ever written. Setting a throwaway user variable afterwards
  broadcasts `WM_SETTINGCHANGE`, so new terminals see the change.
- **D19. The installer refuses an elevated shell.** Everything is per-user; an elevated run
  would create the task and files with the wrong owner. A UAC-filtered admin account in a
  normal window works.
- **D20. Privacy test without storing private data.** `tests/test_repo.py` scans the files
  that get published for real-looking email addresses (only example domains are allowed), tailnet
  hostnames, Tailscale IPs and absolute user-profile paths. It also checks for the current account and
  machine name, which it reads from the environment **at test time**, so they are never written
  into the repo.
- **D21. Demo material uses fake data only.** `docs/demo-status-page.jpg` is a screenshot of
  `hubwatch demo` (fake apps, no probes). The README's `check` sample is rendered from the same
  fake data set, because the build may not probe the real machine. The `list` and `add` samples
  are real output against a scratch data folder.
- **D22. Task query: no console settings, ASCII-only JSON (found in first real run).** The
  first install showed every task check as "PowerShell exited with code 1: #< CLIXML". The
  script set `[Console]::OutputEncoding`, which can throw when the background service has no
  usable console, and with `-EncodedCommand` PowerShell wraps stderr in CLIXML, which hid the
  reason. The script now leaves the console alone and escapes non-ASCII as `\uXXXX`, so any
  code page reads the same JSON; a failure outside the per-task try/catch comes back as
  `{"fatal": "..."}` on stdout; and stderr CLIXML is unwrapped into plain text for the
  "unknown" detail. The status page headline now says "Only sample apps so far" instead of
  "No apps registered yet" when only samples are listed. A second real run then reported
  "Argument types do not match": casting the per-task dictionary to `[pscustomobject]` inside
  the loop fails on Windows PowerShell 5.1, so rows are now plain hashtables, and the fatal
  message includes the script line number.
