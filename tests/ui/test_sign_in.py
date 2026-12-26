"""Choosing a username and password after the launcher's sign-in, and changing them in Profile, in a real browser."""

from __future__ import annotations

import re
import sqlite3
from contextlib import closing

import httpx
import pytest
from playwright.sync_api import expect

from conftest import OWNER_PASSWORD, OWNER_TOKEN, OWNER_USERNAME, wait_for_results

NEW_PASSWORD = "Another-Owner-2"  # gitleaks:allow (invented)


@pytest.fixture
def no_password(live_server):
    """The owner of a new copy: nothing chosen yet."""
    with closing(sqlite3.connect(live_server.live_path)) as conn, conn:
        conn.execute("DELETE FROM user_credentials")


def launch(page, base_url):
    minted = httpx.post(f"{base_url}/api/v1/auth/launch-ticket", headers={"Authorization": f"Bearer {OWNER_TOKEN}"})
    minted.raise_for_status()
    page.goto(f"/#launch={minted.json()['ticket']}")
    wait_for_results(page)


def sign_out(page):
    page.evaluate("() => document.getElementById('logout-button').click()")
    page.wait_for_selector("#auth-gate.is-visible")


def sign_in(page, username, password):
    page.fill("#auth-username", username)
    page.fill("#auth-password", password)
    page.click("#auth-submit")
    page.wait_for_selector("#auth-gate.is-visible", state="detached", timeout=15_000)


def test_the_gate_asks_for_a_username_and_password_and_no_token(page):
    page.goto("/")
    page.wait_for_selector("#auth-gate.is-visible")
    expect(page.locator("#auth-help")).to_have_text("Sign in with your username and password.")
    expect(page.locator("#auth-gate")).not_to_contain_text(re.compile("token", re.I))
    expect(page.locator("#register-form")).to_be_hidden()


def test_the_gate_says_how_to_choose_them_when_there_are_none(page, no_password):
    page.goto("/")
    page.wait_for_selector("#auth-gate.is-visible")
    expect(page.locator("#auth-help")).to_contain_text("No username and password have been chosen yet")
    expect(page.locator("#auth-help")).to_contain_text("Open Pipeline")


def test_the_first_launch_asks_for_them_and_they_open_the_gate(page, base_url, no_password):
    launch(page, base_url)
    dialog = page.locator("#credentials-dialog")
    expect(dialog).to_be_visible()
    dialog.get_by_label("Username").fill("sam")
    dialog.get_by_label("New password", exact=True).fill(NEW_PASSWORD)
    dialog.get_by_label("New password again").fill("Something-Else-3")
    dialog.get_by_role("button", name="Save username and password").click()
    expect(dialog.locator(".form-status")).to_have_text("The two new passwords do not match.")
    dialog.get_by_label("New password again").fill(NEW_PASSWORD)
    dialog.get_by_role("button", name="Save username and password").click()
    expect(dialog).to_be_hidden()

    sign_out(page)
    sign_in(page, "Sam", NEW_PASSWORD)
    wait_for_results(page)
    expect(page.locator(".opportunity-card").first).to_be_visible()


def test_not_now_closes_the_question_and_it_comes_back_at_the_next_launch(page, base_url, no_password):
    launch(page, base_url)
    dialog = page.locator("#credentials-dialog")
    dialog.get_by_label("New password", exact=True).fill("half typed")
    page.click("#credentials-later")
    expect(dialog).to_be_hidden()
    expect(dialog.locator("input")).to_have_count(0)
    page.reload()
    wait_for_results(page)
    expect(dialog).to_be_hidden()
    page.goto("about:blank")  # going to #launch= from the same page would not load it again
    launch(page, base_url)
    expect(dialog).to_be_visible()


def test_a_launch_asks_nothing_once_they_are_chosen(page, base_url):
    with page.expect_response(lambda response: response.url.endswith("/api/v1/auth/credentials")):
        launch(page, base_url)
    expect(page.locator("#credentials-dialog")).to_be_hidden()


@pytest.mark.allow_page_errors  # the wrong current password is a 403
def test_profile_changes_the_password_with_the_current_one(owner_page):
    owner_page.goto("/profile")
    block = owner_page.locator(".account-sign-in")
    expect(block).to_contain_text(f"You sign in as {OWNER_USERNAME}.")
    status = block.locator(".form-status")
    save = block.get_by_role("button", name="Save username and password")
    block.get_by_label("Current password").fill("Not-The-One-9")
    block.get_by_label("New password", exact=True).fill(NEW_PASSWORD)
    block.get_by_label("New password again").fill(NEW_PASSWORD)
    save.click()
    expect(status).to_have_text("That is not your current password")
    block.get_by_label("Current password").fill(OWNER_PASSWORD)
    save.click()
    expect(status).to_have_text(f"Saved. Sign in as {OWNER_USERNAME}.")
    expect(block.get_by_label("Current password")).to_have_value("")

    sign_out(owner_page)
    expect(owner_page.locator("#auth-password")).to_have_value("")
    sign_in(owner_page, OWNER_USERNAME, NEW_PASSWORD)
