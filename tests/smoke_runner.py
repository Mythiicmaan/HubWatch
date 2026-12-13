"""Launched by test_smoke.py in a separate process: `hubwatch serve` with mocked probes.

Every probe is replaced by a fake, and the real system calls are booby-trapped, so the
smoke test can never touch real scheduled tasks, ports, processes, keyring or SMTP.
"""

import pathlib
import subprocess
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

import keyring  # noqa: E402
import psutil  # noqa: E402

from hubwatch import probes  # noqa: E402
from hubwatch.cli import main  # noqa: E402
from hubwatch.probes import CheckResult, Status, TaskInfo  # noqa: E402


def _forbidden(*_args, **_kwargs):
    raise RuntimeError("smoke test must not touch the real system")


subprocess.run = _forbidden
psutil.process_iter = _forbidden
psutil.net_connections = _forbidden
keyring.get_password = _forbidden

probes.query_tasks = lambda names, timeout=30.0, runner=None: {
    n: TaskInfo(n, True, "Running", 0x41301) for n in names
}
probes.check_port = lambda port, timeout=3.0: CheckResult("port", Status.UP, f"fake: {port} open")
probes.check_http = lambda url, timeout=3.0: CheckResult("health", Status.UP, "fake: HTTP 200")
probes.running_process_names = lambda: {"democliptray.exe"}

if __name__ == "__main__":
    sys.exit(main(["serve"]))
