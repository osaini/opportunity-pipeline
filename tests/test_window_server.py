"""Windows on the student's own computer when the app runs on another one: integrations/window_server.py, scripts/remote_link.py."""

import importlib.util
import json
import os
import socket
import sys
import tempfile
import types
import unittest
from contextlib import redirect_stderr
from io import StringIO
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))

try:
    import realdata_guard
except ImportError:  # imported as tests.<module>, with tests/ not on sys.path
    from tests import realdata_guard

from opportunity_app.apply import agent as apply_agent
from opportunity_app.apply import runs as apply_runs
from opportunity_app.integrations import window_server as ws
from opportunity_app.outreach.forms import FormSubmitter

realdata_guard.install()

SECRET = "s3cret-path-that-is-long-enough-zq91"
ROOT = Path(__file__).resolve().parent.parent


def load_link():
    spec = importlib.util.spec_from_file_location("remote_link_script", ROOT / "scripts" / "remote_link.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class FakePlaywright:
    """Records which way a browser was started."""

    def __init__(self, error=None):
        self.calls, self.error, self.chromium = [], error, self

    def launch(self, **options):
        self.calls.append(("launch", options))
        return "local browser"

    def connect(self, address, **options):
        self.calls.append(("connect", address, options))
        if self.error:
            raise self.error
        return "their browser"


class WindowServerCase(unittest.TestCase):
    def setUp(self):
        listener = socket.create_server(("127.0.0.1", 0))
        self.addCleanup(listener.close)
        self.listener = listener
        self.address = f"ws://127.0.0.1:{listener.getsockname()[1]}/{SECRET}"
        self.configure(self.address)

    def configure(self, value):
        patch = mock.patch.dict(os.environ, {ws.WINDOW_ENV: value})
        patch.start()
        self.addCleanup(patch.stop)


class LaunchTests(WindowServerCase):
    def test_with_nothing_configured_every_browser_is_this_computers(self):
        self.configure("")
        for headless in (True, False):
            playwright = FakePlaywright()
            self.assertEqual(ws.launch_browser(playwright, headless=headless, args=["--a"]), "local browser")
            self.assertEqual(playwright.calls, [("launch", {"headless": headless, "args": ["--a"]})])

    def test_a_headless_browser_stays_here_and_a_visible_one_opens_there_with_the_same_options(self):
        playwright = FakePlaywright()
        ws.launch_browser(playwright, headless=True, args=["--a"])
        self.assertEqual(ws.launch_browser(playwright, headless=False, args=["--guard"]), "their browser")
        self.assertEqual(playwright.calls[0][0], "launch")
        kind, address, options = playwright.calls[1]
        self.assertEqual((kind, address), ("connect", self.address))
        self.assertEqual(json.loads(options["headers"]["x-playwright-launch-options"]), {"headless": False, "args": ["--guard"]})

    def test_a_computer_that_is_off_is_said_and_no_window_opens_here_instead(self):
        self.listener.close()
        playwright = FakePlaywright()
        with self.assertRaises(ws.WindowUnavailable) as caught:
            ws.launch_browser(playwright, headless=False)
        self.assertEqual((str(caught.exception), playwright.calls), (ws.NOT_ANSWERING, []))
        self.assertEqual(ws.window_problem(), ws.NOT_ANSWERING)

    def test_a_refused_connection_never_repeats_the_secret(self):
        with self.assertRaises(ws.WindowUnavailable) as caught:
            ws.launch_browser(FakePlaywright(RuntimeError(f"WebSocket error: {self.address} 400")), headless=False)
        self.assertNotIn(SECRET, str(caught.exception))
        self.assertIsNone(caught.exception.__cause__)

    def test_only_a_loopback_address_with_a_long_secret_is_used(self):
        for bad in (f"ws://10.0.0.5:9000/{SECRET}", f"wss://127.0.0.1:9000/{SECRET}", "ws://127.0.0.1:9000/", "ws://127.0.0.1:9000/short",
                    f"ws://127.0.0.1/{SECRET}", f"ws://127.0.0.1:99999/{SECRET}", f"ws://user@127.0.0.1:9000/{SECRET}"):
            with self.subTest(bad), self.assertRaises(ws.WindowUnavailable) as caught:
                ws.window_server(bad)
            self.assertEqual(str(caught.exception), ws.BAD_ADDRESS)


class FeatureTests(WindowServerCase):
    def test_a_contact_form_with_no_window_says_why_and_that_nothing_was_sent(self):
        self.listener.close()
        # A stand-in for the package, so this runs where Playwright is not installed.
        package = types.ModuleType("playwright.sync_api")
        package.sync_playwright = lambda: mock.Mock(start=FakePlaywright)
        with mock.patch.dict(sys.modules, {"playwright": types.ModuleType("playwright"), "playwright.sync_api": package}), \
                FormSubmitter(headed=True, person_wait=5, resolve=lambda *_a, **_k: ["93.184.216.34"], route_hook=lambda _route: None) as submitter:
            result = submitter.submit("https://acme.example/contact", identity={}, subject="s", body="b", attachment=None, name="t")
        self.assertEqual((result["outcome"], result["note"]), ("failed", f"{ws.NOT_ANSWERING}. Nothing was sent"))

    def test_apply_for_me_opens_its_window_through_it(self):
        playwright = FakePlaywright()
        self.assertEqual(apply_agent._launch_browser(playwright, headless=False, args=[]), "their browser")

    def test_a_server_with_no_display_can_use_apply_for_me_when_the_students_computer_answers(self):
        self.addCleanup(apply_runs._PROBE_CACHE.update, at=0.0, answer="")
        apply_runs._PROBE_CACHE.update(at=apply_runs.monotonic(), answer="")
        with mock.patch.object(apply_runs.sys, "platform", "linux"), mock.patch.dict(os.environ, {"DISPLAY": "", "WAYLAND_DISPLAY": ""}):
            self.assertEqual(apply_runs.PlaywrightProbe().available(), "")
            self.listener.close()
            self.assertEqual(apply_runs.PlaywrightProbe().available(), ws.NOT_ANSWERING)


class RemoteLinkTests(unittest.TestCase):
    def setUp(self):
        self.link = load_link()

    def test_both_ends_of_the_tunnel_are_loopback(self):
        command = self.link.ssh_command("server", 8765, 9100)
        self.assertEqual(command[command.index("-L") + 1], "127.0.0.1:8765:127.0.0.1:8765")
        self.assertEqual(command[command.index("-R") + 1], "127.0.0.1:9100:127.0.0.1:9100")
        self.assertEqual(command[-2:], ["--", "server"])
        self.assertNotIn("-R", self.link.ssh_command("server", 8765, None))

    def test_without_a_server_named_it_starts_nothing(self):
        for env in ("", "PIPELINE_REMOTE_HOST=\n", "PIPELINE_REMOTE_HOST=-oProxyCommand=x\n", f"PIPELINE_REMOTE_HOST=s\n{ws.WINDOW_ENV}=ws://10.0.0.5:9/{SECRET}\n"):
            with self.subTest(env), tempfile.TemporaryDirectory() as folder, mock.patch.object(self.link, "ROOT", Path(folder)), \
                    mock.patch.object(self.link.subprocess, "Popen") as popen, redirect_stderr(StringIO()) as said:
                (Path(folder) / ".env").write_text(env, encoding="utf-8")
                self.assertEqual(self.link.main([]), 2)
                popen.assert_not_called()
                self.assertNotIn(SECRET, said.getvalue())


if __name__ == "__main__":
    unittest.main()
