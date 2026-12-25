"""The owner's username and password: choosing them, signing in with them, changing them, and resetting from a terminal."""

import sys
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))

import realdata_guard  # noqa: E402

realdata_guard.install()

from fastapi.testclient import TestClient  # noqa: E402

from helpers_platform import build_and_migrate  # noqa: E402
from opportunity_app import STATIC_DIR, setup  # noqa: E402
from opportunity_app.accounts import auth  # noqa: E402
from opportunity_app.api import create_app  # noqa: E402
from opportunity_app.core import schema  # noqa: E402
from opportunity_app.core.database import connect_product  # noqa: E402
from opportunity_app.core.schema import LOCAL_USER_ID  # noqa: E402
from opportunity_app.web import context  # noqa: E402

REPO = Path(__file__).resolve().parents[1]
OWNER = "owner-sign-in-token"
FIRST = "FirstPassword1"  # gitleaks:allow (invented)
SECOND = "SecondPassword2"  # gitleaks:allow (invented)
CREDENTIALS = "/api/v1/auth/credentials"


class OwnerSignInCase(unittest.TestCase):
    def setUp(self):
        self.tempdir = tempfile.TemporaryDirectory()
        self.addCleanup(self.tempdir.cleanup)
        _, self.platform_path = build_and_migrate(Path(self.tempdir.name))
        self.app = create_app(db_path=self.platform_path, access_token=OWNER, admin_token="admin-token", static_dir=STATIC_DIR)

    def choose(self, username="sam", password=FIRST):
        with closing(connect_product(self.platform_path)) as conn:
            auth.set_owner_sign_in(conn, username, password)

    def launched_browser(self):
        """A browser the launcher signed in, sending the CSRF header as the page does."""
        browser = TestClient(self.app)
        self.addCleanup(browser.close)
        ticket = browser.post("/api/v1/auth/launch-ticket", headers={"Authorization": f"Bearer {OWNER}"}).json()["ticket"]
        self.assertEqual(browser.post("/api/v1/session", json={"launch_ticket": ticket}).status_code, 200)
        browser.headers["X-CSRF-Token"] = browser.cookies["pipeline_csrf"]
        return browser

    def sign_in(self, username, password):
        with TestClient(self.app) as client:
            return client.post("/api/v1/session", json={"username": username, "password": password})


class ChoosingTests(OwnerSignInCase):
    def test_the_launched_owner_chooses_a_username_and_password_and_signs_in_with_them(self):
        browser = self.launched_browser()
        self.assertEqual(browser.get("/api/v1/auth/options").json(), {"password_set": False, "public_signup": False})
        self.assertEqual(browser.get(CREDENTIALS).json(), {"password_set": False, "username": "", "sign_in_skipped": False})
        saved = browser.put(CREDENTIALS, json={"username": " Sam.R ", "password": FIRST})
        self.assertEqual(saved.status_code, 200, saved.text)
        self.assertEqual(saved.json()["username"], "Sam.R")
        self.assertNotIn(FIRST, saved.text)
        self.assertTrue(browser.get("/api/v1/auth/options").json()["password_set"])

        signed_in = self.sign_in("sam.r", FIRST)
        self.assertEqual(signed_in.status_code, 200, "case is ignored in the username")
        self.assertEqual(signed_in.json()["user_id"], LOCAL_USER_ID)
        self.assertIsNone(signed_in.json()["api_token"])
        self.assertEqual(self.sign_in("sam.r", FIRST.lower()).status_code, 401)
        self.assertEqual(self.sign_in("someone", FIRST).status_code, 401)

    def test_nobody_can_claim_the_account_without_already_being_signed_in(self):
        body = {"username": "mallory", "password": FIRST}
        with TestClient(self.app) as stranger:
            self.assertEqual(stranger.put(CREDENTIALS, json=body).status_code, 401)
            self.assertEqual(stranger.get(CREDENTIALS).status_code, 401)
            # The token in .env is for scripts, which must not change how the owner signs in.
            bearer = {"Authorization": f"Bearer {OWNER}"}
            self.assertEqual(stranger.put(CREDENTIALS, json=body, headers=bearer).status_code, 403)
            self.assertFalse(stranger.get("/api/v1/auth/options").json()["password_set"])
        browser = self.launched_browser()
        del browser.headers["X-CSRF-Token"]
        self.assertEqual(browser.put(CREDENTIALS, json=body).status_code, 403, "a page on another site cannot either")

    def test_a_student_account_cannot_read_or_change_the_owners_sign_in(self):
        with closing(connect_product(self.platform_path)) as conn:
            auth.register_student(conn, "kai@example.com", FIRST, "Kai")
        with TestClient(self.app) as student:
            signed_in = student.post("/api/v1/session", json={"username": "kai@example.com", "password": FIRST})
            self.assertNotEqual(signed_in.json()["user_id"], LOCAL_USER_ID)
            student.headers["X-CSRF-Token"] = student.cookies["pipeline_csrf"]
            self.assertEqual(student.get(CREDENTIALS).status_code, 403)
            self.assertEqual(student.put(CREDENTIALS, json={"username": "kai", "password": SECOND}).status_code, 403)

    def test_a_poor_username_or_password_is_refused_and_nothing_is_saved(self):
        browser = self.launched_browser()
        for username, password in (("a b c", FIRST), ("-sam", FIRST), ("sam", "alllowercase1"), ("sam", "Short1"), ("sa", FIRST)):
            with self.subTest(username=username, password=password):
                self.assertEqual(browser.put(CREDENTIALS, json={"username": username, "password": password}).status_code, 422)
        self.assertFalse(browser.get(CREDENTIALS).json()["password_set"])


class ChangingTests(OwnerSignInCase):
    def test_a_change_needs_the_current_password(self):
        self.choose()
        browser = self.launched_browser()
        for given in (None, "NotThePassword1"):
            refused = browser.put(CREDENTIALS, json={"username": "sam", "password": SECOND, "current_password": given})
            self.assertEqual(refused.status_code, 403)
            self.assertEqual(refused.json()["detail"], "That is not your current password")
        self.assertEqual(self.sign_in("sam", FIRST).status_code, 200, "nothing changed")
        changed = browser.put(CREDENTIALS, json={"username": "samr", "password": SECOND, "current_password": FIRST})
        self.assertEqual(changed.status_code, 200, changed.text)
        self.assertEqual(self.sign_in("samr", SECOND).status_code, 200)
        self.assertEqual(self.sign_in("samr", FIRST).status_code, 401)
        self.assertEqual(self.sign_in("sam", SECOND).status_code, 401)

    def test_an_owner_registered_by_email_keeps_signing_in_with_it(self):
        with closing(connect_product(self.platform_path)) as conn:
            auth.register_owner(conn, "owner@example.com", FIRST, "Owner")
            self.assertEqual(auth.owner_sign_in(conn), {"password_set": True, "username": "owner@example.com"})
        self.assertEqual(self.sign_in("Owner@Example.com", FIRST).json()["user_id"], LOCAL_USER_ID)


class GuessingTests(OwnerSignInCase):
    def test_repeated_wrong_passwords_make_the_sign_in_page_wait(self):
        self.choose()
        for _ in range(context.PASSWORD_FAILURE_LIMIT):
            self.assertEqual(self.sign_in("sam", "WrongPassword1").status_code, 401)
        blocked = self.sign_in("sam", FIRST)
        self.assertEqual(blocked.status_code, 429, "even the right one waits")
        self.assertIn("Too many wrong passwords", blocked.json()["detail"])
        self.assertGreater(int(blocked.headers["Retry-After"]), 0)
        # The launcher does not use the password, so nobody can lock the owner out by guessing.
        browser = self.launched_browser()
        self.assertEqual(browser.get("/api/v1/session").status_code, 200)
        self.app.state.ctx.runtime.password_failures = type(self.app.state.ctx.runtime.password_failures)(
            stamp - context.PASSWORD_FAILURE_WINDOW_SECONDS for stamp in self.app.state.ctx.runtime.password_failures
        )
        self.assertEqual(self.sign_in("sam", FIRST).status_code, 200, "it opens again once the window has passed")

    def test_a_right_password_forgets_the_wrong_ones(self):
        self.choose()
        for _ in range(context.PASSWORD_FAILURE_LIMIT - 1):
            self.sign_in("sam", "WrongPassword1")
        self.assertEqual(self.sign_in("sam", FIRST).status_code, 200)
        self.assertEqual(self.sign_in("sam", "WrongPassword1").status_code, 401)
        self.assertEqual(self.sign_in("sam", FIRST).status_code, 200)

    def test_guessing_the_current_password_counts_too(self):
        self.choose()
        browser = self.launched_browser()
        body = {"username": "sam", "password": SECOND, "current_password": "WrongPassword1"}
        for _ in range(context.PASSWORD_FAILURE_LIMIT):
            self.assertEqual(browser.put(CREDENTIALS, json=body).status_code, 403)
        self.assertEqual(browser.put(CREDENTIALS, json={**body, "current_password": FIRST}).status_code, 429)


class SetPasswordCommandTests(OwnerSignInCase):
    def run_command(self, answers, typed=""):
        paths = mock.Mock(platform_db=self.platform_path, env=Path(self.tempdir.name) / "missing.env")
        with mock.patch.dict("os.environ", {"DATABASE_URL": ""}), mock.patch.object(setup.sys, "stdin", mock.Mock(isatty=lambda: True)), \
                mock.patch("builtins.input", return_value=typed), mock.patch.object(setup.getpass, "getpass", side_effect=answers):
            return setup.set_password(paths)

    def test_it_resets_a_forgotten_password_and_keeps_the_username_by_default(self):
        self.choose()
        said = self.run_command([SECOND, SECOND])
        self.assertEqual(said, "Saved. Sign in as sam.")
        self.assertEqual(self.sign_in("sam", SECOND).status_code, 200)
        self.assertEqual(self.sign_in("sam", FIRST).status_code, 401)

    def test_a_mismatch_or_a_poor_password_changes_nothing(self):
        self.choose()
        for answers in ([SECOND, FIRST], ["short", "short"]):
            with self.subTest(answers=answers), self.assertRaisesRegex(SystemExit, "nothing changed"):
                self.run_command(answers)
        self.assertEqual(self.sign_in("sam", FIRST).status_code, 200)

    def test_it_will_not_read_a_password_from_a_pipe(self):
        with mock.patch.object(setup.sys, "stdin", mock.Mock(isatty=lambda: False)), self.assertRaisesRegex(SystemExit, "in a terminal"):
            setup.set_password(mock.Mock(platform_db=self.platform_path))


class MigrationTests(OwnerSignInCase):
    def test_the_username_column_is_added_once_and_a_second_run_changes_nothing(self):
        self.choose()
        sql = (REPO / "migrations" / "0052_sign_in_username.sql").read_text(encoding="utf-8")
        with closing(connect_product(self.platform_path)) as conn:
            self.assertIn("0052_sign_in_username.sql", {row[0] for row in conn.execute("SELECT name FROM schema_migrations")})
            schema._apply_sign_in_username(conn, sql)
            self.assertEqual([row[0] for row in conn.execute("SELECT username FROM user_credentials")], ["sam"])


if __name__ == "__main__":
    unittest.main()
