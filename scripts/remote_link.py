"""Use an app that runs on another computer as if it ran here: the dashboard's address, and the windows it opens.

    py -3 scripts/remote_link.py            (python3 on macOS and Linux)

For a student whose app runs on a home server. It reads three settings from this checkout's .env and keeps one SSH
connection open:

* ``PIPELINE_REMOTE_HOST``: the server, as ``ssh`` knows it. http://127.0.0.1:8765 here becomes the app there, so the
  app stays loopback-only on both computers.
* ``PIPELINE_WINDOW_SERVER`` (optional): ``ws://127.0.0.1:PORT/SECRET``, the same value as in the server's .env. A
  Playwright server listens here on that port, and the server's own 127.0.0.1:PORT reaches it, so Finish in browser and
  Apply for me open their windows on this computer.

It ends when either part ends, so whatever started it (a scheduled task) can start it again. It prints no secret.
"""

from __future__ import annotations

import argparse
import subprocess
import sys
import time
from pathlib import Path
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from opportunity_app.integrations.window_server import WINDOW_ENV, WindowUnavailable, window_server  # noqa: E402
from pipeline_core.env import iter_env_pairs  # noqa: E402

HOST_ENV = "PIPELINE_REMOTE_HOST"
DEFAULT_PORT = 8765
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def ssh_command(host: str, port: int, window_port: int | None) -> list[str]:
    command = [
        "ssh", "-N", "-T", "-o", "BatchMode=yes", "-o", "ExitOnForwardFailure=yes", "-o", "ConnectTimeout=10",
        "-o", "ServerAliveInterval=15", "-o", "ServerAliveCountMax=3", "-L", f"127.0.0.1:{port}:127.0.0.1:{port}",
    ]
    if window_port:
        command += ["-R", f"127.0.0.1:{window_port}:127.0.0.1:{window_port}"]
    return [*command, "--", host]


def window_command(address: str) -> list[str]:
    """Playwright's own node and command line, run directly so that ending this process ends the server."""
    from playwright._impl._driver import compute_driver_executable

    parts = urlsplit(address)
    # --unsafe: the app sends the browser switches its guards are made of. Only a caller that knows the secret path gets in.
    return [*map(str, compute_driver_executable()), "run-server", "--host", "127.0.0.1", "--port", str(parts.port), "--path", parts.path, "--unsafe"]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--port", type=int, default=DEFAULT_PORT, help="the dashboard's port on both computers")
    args = parser.parse_args(argv)
    settings = dict(iter_env_pairs(ROOT / ".env"))
    host = settings.get(HOST_ENV, "")
    if not host or host.startswith("-"):
        print(f"Set {HOST_ENV} in {ROOT / '.env'} to the computer the app runs on", file=sys.stderr)
        return 2
    try:
        address = window_server(settings.get(WINDOW_ENV, ""))
    except WindowUnavailable as exc:
        print(exc, file=sys.stderr)
        return 2
    parts: list[subprocess.Popen[bytes]] = []
    try:
        if address:
            parts.append(subprocess.Popen(window_command(address), stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, creationflags=NO_WINDOW))
        parts.append(subprocess.Popen(
            ssh_command(host, args.port, urlsplit(address).port if address else None), stdin=subprocess.DEVNULL, creationflags=NO_WINDOW))
        while all(part.poll() is None for part in parts):
            time.sleep(1)
        return next(part.returncode for part in parts if part.returncode is not None) or 1
    except KeyboardInterrupt:
        return 0
    finally:
        for part in parts:
            if part.poll() is None:
                part.terminate()


if __name__ == "__main__":
    raise SystemExit(main())
