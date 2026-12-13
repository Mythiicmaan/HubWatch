"""Command-line interface: `hubwatch <command>`.

Exit codes: 0 ok, 1 problem found (an app is down, no free port, send failed),
2 usage/config error, 3 another HubWatch service is already running.
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from typing import Sequence

from hubwatch import __version__, ports
from hubwatch.config import Config, ConfigError, load_config
from hubwatch.paths import Paths
from hubwatch.registry import (
    KINDS,
    App,
    RegistryError,
    find_app,
    load_registry,
    save_registry,
    validate_registry,
)

EXIT_OK = 0
EXIT_PROBLEM = 1
EXIT_USAGE = 2
EXIT_ALREADY_RUNNING = 3


class CliError(Exception):
    """A user-facing error; printed without a traceback."""


def _err(message: str) -> None:
    if sys.stderr is not None:
        print(f"hubwatch: error: {message}", file=sys.stderr)


def format_table(headers: Sequence[str], rows: Sequence[Sequence[str]]) -> str:
    widths = [len(h) for h in headers]
    for row in rows:
        for i, cell in enumerate(row):
            widths[i] = max(widths[i], len(cell))
    lines = ["  ".join(h.ljust(widths[i]) for i, h in enumerate(headers)).rstrip()]
    for row in rows:
        lines.append("  ".join(cell.ljust(widths[i]) for i, cell in enumerate(row)).rstrip())
    return "\n".join(lines)


def _load(paths: Paths) -> tuple[Config, list[App]]:
    paths.ensure()
    return load_config(paths.config), load_registry(paths.registry)


def _next_port(cfg: Config, apps: Sequence[App]) -> int:
    registered = {a.port for a in apps if a.port is not None}
    port = ports.next_free_port(registered, reserved={cfg.status_page.port})
    if port is None:
        raise CliError(
            f"no free port in {ports.PORT_RANGE_START}-{ports.PORT_RANGE_END} "
            "(all registered, listening or reserved)"
        )
    return port


# --------------------------------------------------------------------------- commands


def cmd_init(args: argparse.Namespace, paths: Paths) -> int:
    _cfg, apps = _load(paths)
    samples = sum(1 for a in apps if a.sample)
    print(f"Data folder : {paths.root}")
    print(f"Config      : {paths.config}")
    print(f"Registry    : {paths.registry} ({len(apps)} apps, {samples} samples)")
    print(f"Logs        : {paths.logs}")
    if samples:
        print("Sample apps never send alerts. Remove them with: hubwatch remove --samples")
    return EXIT_OK


def cmd_paths(args: argparse.Namespace, paths: Paths) -> int:
    print(f"data     {paths.root}")
    print(f"config   {paths.config}")
    print(f"registry {paths.registry}")
    print(f"logs     {paths.logs}")
    return EXIT_OK


def cmd_port_next(args: argparse.Namespace, paths: Paths) -> int:
    cfg, apps = _load(paths)
    try:
        print(_next_port(cfg, apps))
    except CliError as exc:
        _err(str(exc))
        return EXIT_PROBLEM
    return EXIT_OK


def _port_arg(value: str) -> int | str:
    if value.lower() == "next":
        return "next"
    try:
        port = int(value)
    except ValueError:
        raise argparse.ArgumentTypeError("port must be a number or 'next'") from None
    if not 1 <= port <= 65_535:
        raise argparse.ArgumentTypeError("port must be between 1 and 65535")
    return port


def cmd_add(args: argparse.Namespace, paths: Paths) -> int:
    cfg, apps = _load(paths)
    if find_app(apps, args.name):
        raise CliError(f"an app named {args.name!r} is already registered (remove it first)")
    port = args.port
    if port == "next":
        port = _next_port(cfg, apps)
    elif port is not None and port == cfg.status_page.port:
        raise CliError(f"port {port} is reserved for the HubWatch status page")
    app = App(
        name=args.name,
        kind=args.kind,
        port=port,
        task=args.task,
        health_url=args.health,
        process=args.process,
    )
    updated = validate_registry([*apps, app])
    save_registry(paths.registry, updated)
    added = updated[-1]
    details = ", ".join(f"{k}={v}" for k, v in added.to_dict().items() if k not in ("name", "kind"))
    print(f"Added {added.name} ({added.kind}{': ' + details if details else ''})")
    return EXIT_OK


def cmd_list(args: argparse.Namespace, paths: Paths) -> int:
    _cfg, apps = _load(paths)
    if args.json:
        print(json.dumps([a.to_dict() for a in apps], indent=2))
        return EXIT_OK
    if not apps:
        print("No apps registered. Add one with: hubwatch add NAME --kind web --port next")
        return EXIT_OK
    rows = [
        [
            a.name,
            a.kind,
            str(a.port) if a.port is not None else "-",
            a.task or "-",
            a.health_url or "-",
            a.process or "-",
            "sample" if a.sample else "",
        ]
        for a in apps
    ]
    print(format_table(["NAME", "KIND", "PORT", "TASK", "HEALTH", "PROCESS", "NOTE"], rows))
    return EXIT_OK


def cmd_remove(args: argparse.Namespace, paths: Paths) -> int:
    _cfg, apps = _load(paths)
    if args.samples:
        if args.name:
            raise CliError("give either a NAME or --samples, not both")
        kept = [a for a in apps if not a.sample]
        save_registry(paths.registry, kept)
        print(f"Removed {len(apps) - len(kept)} sample app(s).")
        return EXIT_OK
    if not args.name:
        raise CliError("give the NAME of the app to remove (or --samples)")
    app = find_app(apps, args.name)
    if app is None:
        raise CliError(f"no app named {args.name!r}")
    save_registry(paths.registry, [a for a in apps if a is not app])
    print(f"Removed {app.name}.")
    return EXIT_OK


def cmd_check(args: argparse.Namespace, paths: Paths) -> int:
    from hubwatch.probes import Prober, Status

    cfg, apps = _load(paths)
    if args.name:
        app = find_app(apps, args.name)
        if app is None:
            raise CliError(f"no app named {args.name!r}")
        apps = [app]
    if not apps:
        print("No apps registered.")
        return EXIT_OK
    results = Prober(timeout=cfg.watch.probe_timeout_seconds).probe(apps)
    if args.json:
        payload = [dict(results[a.name].to_dict(), kind=a.kind, sample=a.sample) for a in apps]
        print(json.dumps(payload, indent=2))
    else:
        rows = []
        for a in apps:
            r = results[a.name]
            status = str(r.status).upper() + (" (sample)" if a.sample else "")
            rows.append([a.name, a.kind, status, r.summary])
        print(format_table(["NAME", "KIND", "STATUS", "DETAILS"], rows))
    down = [a.name for a in apps if results[a.name].status == Status.DOWN and not a.sample]
    return EXIT_PROBLEM if down else EXIT_OK


def cmd_test_email(args: argparse.Namespace, paths: Paths) -> int:
    from hubwatch.alerts import EmailNotifier

    cfg, _apps = _load(paths)
    if not cfg.email.enabled:
        print("Email is disabled in config.toml ([email] enabled = false); nothing sent.")
        return EXIT_OK
    notifier = EmailNotifier(cfg.email)
    ok = notifier.send(
        "[HubWatch] Test message",
        "This is a test message from HubWatch.\nIf you can read it, down/recovery alerts will reach you.\n",
    )
    if ok:
        print("Test email sent to the configured recipient.")
        return EXIT_OK
    _err(f"test email not sent: {notifier.last_error or 'unknown error'}")
    return EXIT_PROBLEM


def cmd_serve(args: argparse.Namespace, paths: Paths) -> int:
    from hubwatch.service import serve

    paths.ensure()
    cfg = load_config(paths.config)
    load_registry(paths.registry)  # create/validate before going into the background
    return serve(paths, cfg, console=not args.quiet)


def cmd_stop(args: argparse.Namespace, paths: Paths) -> int:
    from hubwatch.lock import is_locked

    if not is_locked(paths.lock_file):
        print("HubWatch is not running.")
        return EXIT_OK
    paths.stop_file.write_text("stop\n", encoding="utf-8")
    deadline = time.monotonic() + args.timeout
    while time.monotonic() < deadline:
        if not is_locked(paths.lock_file):
            print("HubWatch stopped.")
            return EXIT_OK
        time.sleep(0.25)
    _err(f"HubWatch did not stop within {args.timeout:g}s")
    return EXIT_PROBLEM


def cmd_demo(args: argparse.Namespace, paths: Paths) -> int:
    from hubwatch.service import run_demo

    return run_demo(port=args.port, seconds=args.seconds)


# --------------------------------------------------------------------------- parser


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="hubwatch",
        description="Port registry and health watchdog for self-hosted personal apps.",
    )
    parser.add_argument("--version", action="version", version=f"hubwatch {__version__}")
    sub = parser.add_subparsers(dest="command", metavar="COMMAND")
    sub.required = True

    p = sub.add_parser("init", help="create config.toml and apps.toml if missing; show where they are")
    p.set_defaults(func=cmd_init)

    p = sub.add_parser("paths", help="show where HubWatch keeps its files")
    p.set_defaults(func=cmd_paths)

    p = sub.add_parser("port", help="port registry helpers")
    port_sub = p.add_subparsers(dest="port_command", metavar="SUBCOMMAND")
    port_sub.required = True
    pn = port_sub.add_parser(
        "next",
        help=f"print the lowest free port in {ports.PORT_RANGE_START}-{ports.PORT_RANGE_END}",
    )
    pn.set_defaults(func=cmd_port_next)

    p = sub.add_parser("add", help="register an app")
    p.add_argument("name", help="short unique name, e.g. recipes")
    p.add_argument("--kind", "-k", required=True, choices=KINDS, help="web, task or tray")
    p.add_argument("--port", type=_port_arg, help="TCP port on 127.0.0.1, or 'next' to allocate one")
    p.add_argument("--task", help=r"scheduled task name, optionally with folder: \MyApps\Backup")
    p.add_argument("--health", help="health URL, e.g. http://127.0.0.1:8701/health")
    p.add_argument("--process", help="process name for tray apps, e.g. MyTray.exe")
    p.set_defaults(func=cmd_add)

    p = sub.add_parser("list", help="list registered apps")
    p.add_argument("--json", action="store_true", help="machine-readable output")
    p.set_defaults(func=cmd_list)

    p = sub.add_parser("remove", help="unregister an app")
    p.add_argument("name", nargs="?", help="app name")
    p.add_argument("--samples", action="store_true", help="remove all fake sample apps")
    p.set_defaults(func=cmd_remove)

    p = sub.add_parser("check", help="probe every app once and print the result (exit 1 if any is down)")
    p.add_argument("name", nargs="?", help="check only this app")
    p.add_argument("--json", action="store_true", help="machine-readable output")
    p.set_defaults(func=cmd_check)

    p = sub.add_parser("test-email", help="send a test alert using config.toml and the keyring password")
    p.set_defaults(func=cmd_test_email)

    p = sub.add_parser("serve", help="run the watchdog and status page (what the logon task runs)")
    p.add_argument("--quiet", action="store_true", help="log to the log file only")
    p.set_defaults(func=cmd_serve)

    p = sub.add_parser("stop", help="ask the running service to stop")
    p.add_argument("--timeout", type=float, default=15.0, help="seconds to wait (default 15)")
    p.set_defaults(func=cmd_stop)

    p = sub.add_parser("demo", help="serve the status page with fake data (no probes, no email)")
    p.add_argument("--port", type=int, default=0, help="port on 127.0.0.1 (default: any free port)")
    p.add_argument("--seconds", type=float, default=None, help="exit after this many seconds")
    p.set_defaults(func=cmd_demo)

    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    paths = Paths.resolve()
    try:
        return args.func(args, paths)
    except (CliError, ConfigError, RegistryError) as exc:
        _err(str(exc))
        return EXIT_USAGE
