"""Background pollers stop when the session ends.

The Outreach tab polls while a call prep is being written (every 5 seconds) and
looks for bounces after a send (15 s, 45 s, 2 min, 5 min). Before the fix
nothing stopped them on sign-out or session loss: each poll got a 401, and
api() answered every 401 by re-running showAuth(), which blanks the sign-in
error and moves focus to the email field. The student typing a password was
thrown back to the email field every few seconds and never saw the error.

The browser clock is faked so minutes of polling take milliseconds.
"""

from __future__ import annotations

import re
from urllib.parse import urlsplit

import pytest
from playwright.sync_api import expect

from conftest import OWNER_TOKEN, sign_in_as_owner, wait_for_results
from outreach_fakes import COMPOSE_ACCOUNT

BEARER = {"Authorization": f"Bearer {OWNER_TOKEN}"}
SIGN_IN_REJECTED = "That username or password is not right."


def seed_target(page, base_url, **overrides):
    body = {
        "company": "Bovi",
        "channel": "Local accelerators",
        "priority": "P1",
        "website": "https://bovi.example",
        "summary": "Dairy robotics for small farms",
        "source_urls": ["https://bovi.example/"],
        **overrides,
    }
    response = page.request.post(f"{base_url}/api/v1/outreach", headers=BEARER, data=body)
    assert response.status == 201, response.text()
    return response.json()


def is_list_url(url):
    return urlsplit(url).path == "/api/v1/outreach"


def sign_out_and_fail_a_sign_in(page):
    """Sign out, then try a wrong password so the gate shows a sign-in error."""
    with page.expect_response(
        lambda response: response.url.endswith("/api/v1/session") and response.request.method == "DELETE"
    ) as signed_out:
        page.click("#logout-button")
    assert signed_out.value.ok, f"sign-out failed: {signed_out.value.status}"
    page.wait_for_selector("#auth-gate.is-visible")
    page.fill("#auth-username", "sandbox-owner")
    page.fill("#auth-password", "not-the-password")
    page.click("#auth-submit")
    expect(page.locator("#auth-error")).to_have_text(SIGN_IN_REJECTED)
    # showAuth moves focus on a zero-delay timer, which the fake clock holds.
    page.clock.run_for(100)
    page.focus("#auth-password")


def assert_gate_undisturbed(page):
    expect(page.locator("#auth-error")).to_have_text(SIGN_IN_REJECTED)
    focused = page.evaluate("document.activeElement && document.activeElement.id")
    assert focused == "auth-password", f"focus was taken from the password field and given to #{focused}"


def test_a_call_prep_watcher_stops_when_the_student_signs_out(page, base_url):
    page.clock.install()
    page.goto("/")
    sign_in_as_owner(page)
    wait_for_results(page)
    target = seed_target(page, base_url, contact_email="jane@bovi.example", contact_name="Jane Doe")

    signed_out = []
    polls_after_sign_out = []
    polls = []

    def listing(route):
        response = route.fetch()
        payload = response.json()
        for item in payload["items"]:
            item["status"] = "replied"
            item["call_prep_job"] = {"state": "running", "attempts": 1}
        route.fulfill(response=response, json=payload)

    def one_company(route):
        if signed_out:
            polls_after_sign_out.append(route.request.url)
            route.continue_()
            return
        polls.append(route.request.url)
        route.fulfill(json={"id": target["id"], "call_prep_job": {"state": "running", "attempts": 1}})

    page.route(lambda url: is_list_url(url), listing)
    page.route(re.compile(rf".*/api/v1/outreach/{re.escape(target['id'])}$"), one_company)

    page.click("#outreach-nav")
    wait_for_results(page)
    page.locator('#subnav [data-subtab="replied"]').click()
    wait_for_results(page)
    page.clock.run_for(5_100)
    page.wait_for_timeout(200)
    assert polls, "the call prep watcher never polled, so this test proves nothing"

    sign_out_and_fail_a_sign_in(page)
    signed_out.append(True)

    for _ in range(4):
        page.clock.run_for(5_100)
        page.wait_for_timeout(100)
    assert polls_after_sign_out == [], f"the watcher kept polling after sign-out: {polls_after_sign_out}"
    assert_gate_undisturbed(page)
    page.unroute_all(behavior="ignoreErrors")


def test_the_bounce_looks_stop_when_the_student_signs_out(page, base_url):
    page.clock.install()
    page.goto("/")
    sign_in_as_owner(page)
    wait_for_results(page)
    target = seed_target(
        page, base_url, contact_email="jane@bovi.example", contact_name="Jane Doe",
        email_subject="Internship question", email_body="Hi Jane,\n\nWould you be open to a call?\n\nTest Student",
    )
    approved = page.request.post(
        f"{base_url}/api/v1/outreach/{target['id']}/approve", headers=BEARER,
        data={"fingerprint": target["draft_fingerprint"]},
    )
    assert approved.ok, approved.text()
    gmail = {"configured": True, "connected": True, "needs_reconnect": False, "account": COMPOSE_ACCOUNT,
             "attachment": "resume.pdf", "attachment_problem": ""}

    signed_out = []
    looks_before = []
    looks_after_sign_out = []

    def listing(route):
        response = route.fetch()
        route.fulfill(response=response, json={**response.json(), "gmail_drafts": gmail})

    def send(route):
        route.fulfill(json={"kind": "initial", "to": "jane@bovi.example", "cc": "", "account": COMPOSE_ACCOUNT,
                            "attachment": "resume.pdf", "status": "sent", "follow_up_at": "2026-10-02",
                            "message_id": "sent-1", "thread_id": "thread-1", "fingerprint": target["draft_fingerprint"]})

    def inbox_check(route):
        if signed_out:
            looks_after_sign_out.append(route.request.url)
            route.continue_()
            return
        looks_before.append(route.request.url)
        route.fulfill(json={})

    page.route(lambda url: is_list_url(url), listing)
    page.route(f"**/api/v1/outreach/{target['id']}/gmail-send", send)
    page.route("**/api/v1/outreach/inbox-check", inbox_check)

    page.click("#outreach-nav")
    wait_for_results(page)
    button = page.locator("button.outreach-send")
    button.click()
    button.click()
    expect(page.locator("#action-status")).to_contain_text("Sent to jane@bovi.example")
    # The first look is 15 s after the send.
    page.clock.run_for(16_000)
    page.wait_for_timeout(200)
    assert looks_before, "no bounce look ran, so this test proves nothing"

    sign_out_and_fail_a_sign_in(page)
    signed_out.append(True)

    for _ in range(4):
        page.clock.run_for(130_000)
        page.wait_for_timeout(100)
    assert looks_after_sign_out == [], f"bounce looks kept running after sign-out: {looks_after_sign_out}"
    assert_gate_undisturbed(page)
    page.unroute_all(behavior="ignoreErrors")


def test_an_inbox_check_still_running_at_sign_out_says_nothing_and_loads_nothing(page, base_url):
    """The request was sent while signed in and answers after sign-out. Its news is the
    old session's, and acting on it reloads the list, which gets a 401 and re-runs showAuth."""
    page.clock.install()
    page.goto("/")
    sign_in_as_owner(page)
    wait_for_results(page)
    seed_target(page, base_url, contact_email="jane@bovi.example", contact_name="Jane Doe")
    gmail = {"configured": True, "connected": True, "needs_reconnect": False, "account": COMPOSE_ACCOUNT,
             "attachment": "resume.pdf", "attachment_problem": "", "bounce_check": True}

    signed_out = []
    held = []
    lists_after_sign_out = []

    def listing(route):
        response = route.fetch()
        route.fulfill(response=response, json={**response.json(), "gmail_drafts": gmail})

    page.route(lambda url: is_list_url(url), listing)
    page.route("**/api/v1/outreach/inbox-check", lambda route: held.append(route))
    page.on("request", lambda request: signed_out and is_list_url(request.url) and lists_after_sign_out.append(request.url))

    page.click("#outreach-nav")
    wait_for_results(page)
    for _ in range(50):
        if held:
            break
        page.wait_for_timeout(50)
    assert held, "no inbox check was sent on loading Outreach, so this test proves nothing"

    sign_out_and_fail_a_sign_in(page)
    signed_out.append(True)
    held[0].fulfill(json={"replies": [{"company": "Bovi", "from": "jane@bovi.example"}]})
    page.wait_for_timeout(300)

    assert lists_after_sign_out == [], f"the old session's inbox check reloaded the list behind the gate: {lists_after_sign_out}"
    expect(page.locator("#action-status")).to_have_text("")
    assert_gate_undisturbed(page)
    page.unroute_all(behavior="ignoreErrors")


def test_an_inbox_check_whose_list_reload_is_in_flight_at_sign_out_says_nothing(page, base_url):
    """The check answered while signed in, so the list reload it starts is still in flight when
    the student signs out. When that reload comes back, the news is the old session's and must
    not be announced behind the gate."""
    page.clock.install()
    page.goto("/")
    sign_in_as_owner(page)
    wait_for_results(page)
    seed_target(page, base_url, contact_email="jane@bovi.example", contact_name="Jane Doe")
    gmail = {"configured": True, "connected": True, "needs_reconnect": False, "account": COMPOSE_ACCOUNT,
             "attachment": "resume.pdf", "attachment_problem": "", "bounce_check": True}

    answered = []
    held = []

    def listing(route):
        response = route.fetch()
        payload = {**response.json(), "gmail_drafts": gmail}
        if answered and not held:
            held.append((route, payload))
            return
        route.fulfill(response=response, json=payload)

    def inbox_check(route):
        if answered:
            route.fulfill(json={})
            return
        answered.append(True)
        route.fulfill(json={"replies": [{"company": "Bovi", "from": "jane@bovi.example"}]})

    page.route(lambda url: is_list_url(url), listing)
    page.route("**/api/v1/outreach/inbox-check", inbox_check)

    page.click("#outreach-nav")
    for _ in range(100):
        if held:
            break
        page.wait_for_timeout(50)
    assert held, "the list reload after the inbox check never started, so this test proves nothing"

    sign_out_and_fail_a_sign_in(page)
    route, payload = held[0]
    route.fulfill(json=payload)
    page.wait_for_timeout(300)

    expect(page.locator("#action-status")).to_have_text("")
    assert_gate_undisturbed(page)
    page.unroute_all(behavior="ignoreErrors")


@pytest.mark.allow_page_errors  # the held poll is answered with a 401 by design
def test_a_poll_in_flight_at_sign_out_that_comes_back_401_leaves_the_sign_in_gate_alone(page, base_url):
    """The request started under a session that has since ended. Its 401 says nothing new:
    the gate is already up, and re-running showAuth would blank the sign-in error and move focus."""
    page.clock.install()
    page.goto("/")
    sign_in_as_owner(page)
    wait_for_results(page)
    target = seed_target(page, base_url, contact_email="jane@bovi.example", contact_name="Jane Doe")

    held = []

    def listing(route):
        response = route.fetch()
        payload = response.json()
        for item in payload["items"]:
            item["status"] = "replied"
            item["call_prep_job"] = {"state": "running", "attempts": 1}
        route.fulfill(response=response, json=payload)

    page.route(lambda url: is_list_url(url), listing)
    page.route(re.compile(rf".*/api/v1/outreach/{re.escape(target['id'])}$"), lambda route: held.append(route))

    page.click("#outreach-nav")
    wait_for_results(page)
    page.locator('#subnav [data-subtab="replied"]').click()
    wait_for_results(page)
    page.clock.run_for(5_100)
    for _ in range(50):
        if held:
            break
        page.wait_for_timeout(50)
    assert held, "the call prep watcher never polled, so this test proves nothing"

    sign_out_and_fail_a_sign_in(page)
    held[0].fulfill(status=401, json={"detail": "Authentication required"})
    page.wait_for_timeout(200)
    # showAuth moves focus on a zero-delay timer, which the fake clock holds.
    page.clock.run_for(100)
    page.wait_for_timeout(100)

    assert_gate_undisturbed(page)
    page.unroute_all(behavior="ignoreErrors")


@pytest.mark.allow_page_errors  # the held poll is answered with a 401 by design
def test_a_401_from_the_old_session_after_a_successful_re_sign_in_leaves_the_new_session_signed_in(page, base_url):
    """The owner is 'local-user' in every session, so the user id cannot tell the old session
    from the new one. A poll sent before sign-out that answers 401 after the student signed
    back in must not throw the new session to the gate."""
    page.clock.install()
    page.goto("/")
    sign_in_as_owner(page)
    wait_for_results(page)
    target = seed_target(page, base_url, contact_email="jane@bovi.example", contact_name="Jane Doe")

    held = []
    polls_after_release = []

    def listing(route):
        response = route.fetch()
        payload = response.json()
        for item in payload["items"]:
            item["status"] = "replied"
            item["call_prep_job"] = {"state": "running", "attempts": 1}
        route.fulfill(response=response, json=payload)

    def one_company(route):
        if not held:
            held.append(route)
            return
        polls_after_release.append(route.request.url)
        route.fulfill(json={"id": target["id"], "call_prep_job": {"state": "running", "attempts": 1}})

    page.route(lambda url: is_list_url(url), listing)
    page.route(re.compile(rf".*/api/v1/outreach/{re.escape(target['id'])}$"), one_company)

    page.click("#outreach-nav")
    wait_for_results(page)
    page.locator('#subnav [data-subtab="replied"]').click()
    wait_for_results(page)
    page.clock.run_for(5_100)
    for _ in range(50):
        if held:
            break
        page.wait_for_timeout(50)
    assert held, "the call prep watcher never polled, so this test proves nothing"

    with page.expect_response(
        lambda response: response.url.endswith("/api/v1/session") and response.request.method == "DELETE"
    ):
        page.click("#logout-button")
    page.wait_for_selector("#auth-gate.is-visible")
    sign_in_as_owner(page)
    wait_for_results(page)

    held[0].fulfill(status=401, json={"detail": "Authentication required"})
    page.wait_for_timeout(300)
    page.clock.run_for(100)
    page.wait_for_timeout(100)

    assert not page.locator("#auth-gate.is-visible").count(), "the old session's 401 threw the signed-in student to the gate"
    page.unroute_all(behavior="ignoreErrors")
