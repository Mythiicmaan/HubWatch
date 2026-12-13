"""Repository-level checks: install scripts, README, and no personal data in published files.

The PowerShell scripts are never executed or parsed during the build (see DECISIONS.md D2),
so these static checks are the safety net.
"""

import getpass
import os
import re
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
INSTALL = (REPO / "install.ps1").read_text(encoding="utf-8")
UNINSTALL = (REPO / "uninstall.ps1").read_text(encoding="utf-8")
README = (REPO / "README.md").read_text(encoding="utf-8")

# Files that are part of the published repo (PROMPT.md and .claude/ are left untracked).
PUBLISHED_GLOBS = ["*.md", "*.toml", "*.txt", "*.ps1", ".gitignore", ".gitattributes", "hubwatch/*.py", "tests/*.py"]
EXCLUDED = {"PROMPT.md"}


def published_files():
    files = set()
    for pattern in PUBLISHED_GLOBS:
        files.update(p for p in REPO.glob(pattern) if p.is_file() and p.name not in EXCLUDED)
    return sorted(files)


# --------------------------------------------------------------------------- scripts


@pytest.mark.parametrize("name, text", [("install.ps1", INSTALL), ("uninstall.ps1", UNINSTALL)])
def test_scripts_support_whatif_and_are_strict(name, text):
    assert "[CmdletBinding(SupportsShouldProcess = $true)]" in text
    assert "Set-StrictMode -Version Latest" in text
    assert "$ErrorActionPreference = 'Stop'" in text
    assert text.count("$PSCmdlet.ShouldProcess(") >= 5


@pytest.mark.parametrize("name, text", [("install.ps1", INSTALL), ("uninstall.ps1", UNINSTALL)])
def test_scripts_are_ascii_and_balanced(name, text):
    # Windows PowerShell 5.1 reads BOM-less files as ANSI: keep them pure ASCII.
    assert all(ord(ch) < 128 for ch in text), f"{name} contains non-ASCII characters"
    for line_no, line in enumerate(text.splitlines(), 1):
        assert not re.search(r"`\s+$", line), f"{name}:{line_no}: whitespace after line-continuation backtick"
    for open_ch, close_ch in ("{}", "()"):
        assert text.count(open_ch) == text.count(close_ch), f"{name}: unbalanced {open_ch}{close_ch}"


@pytest.mark.parametrize("name, text", [("install.ps1", INSTALL), ("uninstall.ps1", UNINSTALL)])
def test_scripts_never_hardcode_user_paths_or_elevate(name, text):
    lowered = text.lower()
    assert "c:\\users" not in lowered and "c:/users" not in lowered
    assert "$env:localappdata" in lowered
    for forbidden in ("-runlevel highest", "runas", "-verb runas", "schtasks", "funnel", "new-netfirewallrule", "netsh", "upnp"):
        assert forbidden not in lowered, f"{name} mentions {forbidden!r}"
    # Scripts may *print* tailscale commands but never run them.
    for line in text.splitlines():
        if "tailscale" in line.lower():
            assert line.strip().startswith(("Write-Host", "#", "7.")) or "tailscale serve ... off" in line, line


def test_install_creates_venv_with_pinned_requirements():
    assert 'py "-$PythonVersion" -m venv $Venv' in INSTALL
    assert "$PythonVersion = '3.14'" in INSTALL
    assert "-r (Join-Path $RepoRoot 'requirements.txt')" in INSTALL
    assert "--only-binary ':all:'" in INSTALL


def test_install_registers_logon_task_with_required_settings():
    assert "New-ScheduledTaskTrigger -AtLogOn -User $taskUser" in INSTALL
    assert "-LogonType Interactive -RunLevel Limited" in INSTALL
    assert "-MultipleInstances IgnoreNew" in INSTALL
    assert "-RestartCount 3" in INSTALL
    assert "-RestartInterval (New-TimeSpan -Minutes 1)" in INSTALL
    assert "-ExecutionTimeLimit ([TimeSpan]::Zero)" in INSTALL
    assert "-m hubwatch serve --quiet" in INSTALL
    assert "IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)" in INSTALL


def test_install_path_shim_is_per_user():
    assert "'%LOCALAPPDATA%\\HubWatch\\bin'" in INSTALL
    assert "HKCU:\\Environment" in INSTALL
    assert "HKLM" not in INSTALL
    assert "hubwatch.cmd" in INSTALL


def test_uninstall_removes_everything_it_should():
    assert "param(\n    [switch]$KeepData\n)" in UNINSTALL
    assert "Unregister-ScheduledTask -TaskName $TaskName -Confirm:$false" in UNINSTALL
    assert "$StartupLauncher" in UNINSTALL and "Remove Startup-folder launcher" in UNINSTALL
    assert "Remove $BinDirRaw" in UNINSTALL
    assert "Remove-NetFirewallRule" in UNINSTALL
    assert "if ($KeepData)" in UNINSTALL
    assert "tailscale serve --https=$statusPort off" in UNINSTALL
    assert "hubwatch stop" in UNINSTALL


def test_install_and_uninstall_agree_on_locations():
    for token in ("$TaskName        = 'HubWatch'", "Join-Path $env:LOCALAPPDATA 'HubWatch'", "'%LOCALAPPDATA%\\HubWatch\\bin'"):
        compact = re.sub(r"\s+", " ", token)
        assert compact in re.sub(r"\s+", " ", INSTALL), token
        assert compact in re.sub(r"\s+", " ", UNINSTALL), token


# --------------------------------------------------------------------------- README


@pytest.mark.parametrize(
    "heading",
    [
        "## How it works",
        "## Install",
        "## Run",
        "## Auto-start",
        "## Phone access",
        "## Uninstall / rollback",
        "## Troubleshooting",
        "## Dependencies",
        "## HUMAN-STEPS",
    ],
)
def test_readme_has_required_sections(heading):
    assert heading in README


def test_readme_opens_with_portfolio_summary():
    top = README[: README.index("## Contents")]
    for word in ("What it does", "Why", "Stack", "How it's tested", "Demo (fake data)"):
        assert word in top
    assert (REPO / "docs" / "demo-status-page.jpg").is_file()


def test_readme_human_steps_cover_required_items():
    steps = README[README.index("## HUMAN-STEPS") :]
    assert "--kind web" in steps and "--kind task" in steps and "--kind tray" in steps
    assert "keyring" in steps and "homeapps-smtp" in steps
    assert "tailscale serve" in README and "Funnel" in README
    assert "install.ps1 -WhatIf" in steps


def test_every_pinned_package_is_explained():
    pinned = []
    for req in ("requirements.txt", "requirements-dev.txt"):
        for line in (REPO / req).read_text(encoding="utf-8").splitlines():
            if "==" in line and not line.startswith("#"):
                pinned.append(line.split("==")[0].strip())
    assert pinned
    for name in pinned:
        assert name.lower() in README.lower(), f"{name} is not explained in README"


def test_requirements_are_all_pinned():
    for req in ("requirements.txt", "requirements-dev.txt"):
        for line in (REPO / req).read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line or line.startswith("#") or line.startswith("-r "):
                continue
            assert re.fullmatch(r"[A-Za-z0-9_.\-]+==[0-9][0-9A-Za-z.\-]*", line), line


# --------------------------------------------------------------------------- privacy


def test_gitignore_covers_private_data():
    ignore = (REPO / ".gitignore").read_text(encoding="utf-8").splitlines()
    for entry in ("data/", "logs/", "*.db", "exports/", ".env", "config", "config.toml", "apps.toml", ".venv/", ".claude/settings.local.json"):
        assert entry in ignore, entry


EMAIL_RE = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+")
ALLOWED_EMAIL_DOMAINS = {"example.com", "example.org", "example.net", "hubwatch.invalid"}
TAILNET_RE = re.compile(r"\b[a-z0-9-]+\.[a-z0-9-]+\.ts\.net\b")
CGNAT_RE = re.compile(r"\b100\.(?:6[4-9]|[7-9]\d|1[01]\d|12[0-7])\.\d{1,3}\.\d{1,3}\b")
USER_PATH_RE = re.compile(r"[A-Za-z]:[\\/]+users[\\/]+(?!public)", re.IGNORECASE)


@pytest.mark.parametrize("path", published_files(), ids=lambda p: str(p.relative_to(REPO)))
def test_no_personal_data_in_published_files(path):
    text = path.read_text(encoding="utf-8", errors="replace")
    if path.name == "test_repo.py":
        # This file holds the patterns themselves.
        return
    for match in EMAIL_RE.findall(text):
        domain = match.rsplit("@", 1)[1].lower()
        assert domain in ALLOWED_EMAIL_DOMAINS, f"real-looking email address in {path.name}: {match}"
    for match in TAILNET_RE.findall(text):
        assert match.startswith("your-"), f"tailnet hostname in {path.name}: {match}"
    assert not CGNAT_RE.search(text), f"Tailscale IP in {path.name}"
    assert not USER_PATH_RE.search(text), f"user profile path in {path.name}"
    # The current account and machine names are read at test time, never stored.
    for secret in {getpass.getuser(), os.environ.get("COMPUTERNAME", ""), os.environ.get("USERDOMAIN", "")}:
        if secret and len(secret) >= 4:
            assert not re.search(rf"\b{re.escape(secret)}\b", text), f"account or host name found in {path.name}"
