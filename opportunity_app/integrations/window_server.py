"""Open a visible browser window on the student's own computer when the app runs on another one.

An app on a home server has no screen, so Finish in browser and Apply for me could not show the student their window.
With ``PIPELINE_WINDOW_SERVER`` set, a visible window is opened through a Playwright server on the student's computer
(``scripts/remote_link.py`` runs it and the SSH tunnel to it), while the app keeps driving the page: the routes, the
guards and the student's files stay where the app is. A headless browser is always this computer's own, and with the
setting empty every window is too.

The address is ``ws://127.0.0.1:<port>/<secret>``. It must be loopback, which the tunnel makes it, and the secret is what
keeps another account on the server from starting a browser on the student's computer, so no message here repeats it.
"""

from __future__ import annotations

import json
import os
import socket
from typing import Any
from urllib.parse import urlsplit

WINDOW_ENV = "PIPELINE_WINDOW_SERVER"
CONNECT_TIMEOUT_MS = 20_000
MIN_SECRET = 24
NOT_ANSWERING = "The window opens on your own computer, and it is not answering. Check that it is on and signed in, then try again"
BAD_ADDRESS = f"{WINDOW_ENV} must be ws://127.0.0.1:PORT/SECRET, with a secret of at least {MIN_SECRET} characters"
NOT_OPENED = (
    "The window could not open on your own computer. Check that the link to it (scripts/remote_link.py) is running there, "
    "and that both computers have the same Playwright version"
)


class WindowUnavailable(RuntimeError):
    """A window could not open on the student's computer; the message is a sentence for the student, with no address in it."""


def window_server(value: str | None = None) -> str:
    """The configured address (``value``, else the environment's), "" when windows open on this computer.

    Raises WindowUnavailable for an address that is not usable.
    """
    address = (os.environ.get(WINDOW_ENV, "") if value is None else value).strip()
    if not address:
        return ""
    try:
        parts = urlsplit(address)
        port = parts.port
    except ValueError:
        raise WindowUnavailable(BAD_ADDRESS) from None
    if (parts.scheme != "ws" or parts.hostname not in {"127.0.0.1", "localhost"} or not port or parts.username or parts.query
            or len(parts.path.strip("/")) < MIN_SECRET):
        raise WindowUnavailable(BAD_ADDRESS)
    return address


def _listening(address: str, timeout: float) -> bool:
    parts = urlsplit(address)
    try:
        with socket.create_connection((parts.hostname or "", parts.port or 0), timeout=timeout):
            return True
    except OSError:
        return False


def window_problem(timeout: float = 2.0) -> str:
    """"" when windows open here or the student's computer is listening, else the sentence saying what is wrong."""
    try:
        address = window_server()
    except WindowUnavailable as exc:
        return str(exc)
    return NOT_ANSWERING if address and not _listening(address, timeout) else ""


def launch_browser(playwright: Any, **options: Any) -> Any:
    """``chromium.launch(**options)``, on the student's computer when the window is visible and a window server is set."""
    if options.get("headless", True):
        return playwright.chromium.launch(**options)
    address = window_server()
    if not address:
        return playwright.chromium.launch(**options)
    if not _listening(address, 5.0):
        raise WindowUnavailable(NOT_ANSWERING)
    headers = {"x-playwright-browser": "chromium", "x-playwright-launch-options": json.dumps(options)}
    try:
        return playwright.chromium.connect(address, headers=headers, timeout=CONNECT_TIMEOUT_MS)
    except Exception:  # noqa: BLE001 - Playwright's own message quotes the address, secret included
        raise WindowUnavailable(NOT_OPENED) from None
