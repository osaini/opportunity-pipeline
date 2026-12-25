"""First-run setup, written to be driven by a student's coding agent (SETUP.md).

    python -m opportunity_app.setup init          create .env, profile, overlay, databases; turn on
                                                  the hooks that refuse to commit personal data
    python -m opportunity_app.setup status        what is configured, what is missing, what each key unlocks
    python -m opportunity_app.setup validate      check config/profile.json before scoring with it
    python -m opportunity_app.setup set-key NAME  store one secret in .env without echoing it
    python -m opportunity_app.setup set-password  choose or reset the sign-in page's username and password

Every command is idempotent and safe to repeat. Nothing here overwrites a value
the student already set, prints a secret, or reaches the network. Add --json
for output an agent can parse.
"""

from __future__ import annotations

import argparse
import base64
import getpass
import json
import os
import re
import secrets
import shutil
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from pipeline_core.env import iter_env_pairs

from . import ROOT
from .integrations.agent_providers import CLI_CONFIG, cli_available, cli_binary, opt_in_value_is_on
from .outreach.config import ALLOW_CODEX_ENV

MIN_PYTHON = (3, 11)
GENERATED_SECRETS = {
    "PIPELINE_WEB_TOKEN": lambda: secrets.token_urlsafe(32),
    "PIPELINE_EMPLOYER_TOKEN": lambda: secrets.token_urlsafe(32),
    "PIPELINE_ADMIN_TOKEN": lambda: secrets.token_urlsafe(32),
    # A Fernet key is 32 random bytes, urlsafe base64 encoded.
    "PIPELINE_CONNECTION_KEY": lambda: base64.urlsafe_b64encode(os.urandom(32)).decode(),
    "PIPELINE_WEBHOOK_SECRET": lambda: secrets.token_urlsafe(32),
}
KEY_NAME = re.compile(r"^[A-Z][A-Z0-9_]{1,63}$")
EMPTY_OVERLAY = {
    "_note": (
        "Your own sources, layered on config/sources.json. See config/sources.local.example.json "
        "for every option. Only add a board that `pipeline.py discover-ats` confirmed."
    ),
    "enabled_sources": [],
    "disabled_sources": [],
    "ats_sources": [],
    "agent_discovery": {},
    "manual_check_sources": [],
}
# Optional integrations, what each unlocks, and where to get it. Nothing here is
# required: the pipeline runs on the public job boards with no keys at all.
INTEGRATIONS = [
    {
        "id": "usajobs",
        "env": ["USAJOBS_API_KEY", "USAJOBS_CONTACT_EMAIL"],
        "unlocks": "Every federal agency's student and intern postings in one source.",
        "get": "Free: https://developer.usajobs.gov/apirequest/ (use the same email for USAJOBS_CONTACT_EMAIL).",
        "then": 'Add "usajobs:federal-engineering" to enabled_sources in config/sources.local.json.',
    },
    {
        "id": "adzuna",
        "env": ["ADZUNA_APP_ID", "ADZUNA_APP_KEY"],
        "unlocks": "Radius search around your city, reaching small local employers with no modern job board.",
        "get": "Free: https://developer.adzuna.com/",
        "then": "Add an adzuna entry with your city to config/sources.local.json (see the example file).",
    },
    {
        "id": "claude-code",
        "cli": "claude",
        "unlocks": "The outreach deep search and AI drafting, on your own Claude subscription.",
        "get": "Install Claude Code and sign in once by running `claude`.",
    },
    {
        "id": "codex-cli",
        "cli": "codex",
        "unlocks": "The same, on a ChatGPT subscription.",
        "get": "Install Codex CLI and run `codex login`.",
    },
    {
        "id": "anthropic",
        "env": ["ANTHROPIC_API_KEY"],
        "unlocks": "The in-app career agent through the Anthropic API (pay per use).",
        "get": "https://console.anthropic.com/",
    },
    {
        "id": "openai",
        "env": ["OPENAI_API_KEY"],
        "unlocks": "The in-app career agent through the OpenAI API (pay per use).",
        "get": "https://platform.openai.com/",
    },
    {
        "id": "jev",
        "env": ["TYPESAFE_API_KEY"],
        "unlocks": "An optional second-opinion panel on a posting, and (a separate switch, off by default) Jev suggestions for reply and email outcomes. Never changes scores; without it the keyword rules suggest instead. Skip it if you have no access.",
        "get": "TypeSafe (waitlisted): https://typesafe.ai/",
    },
    {
        "id": "gmail-drafts",
        "env": ["GOOGLE_OAUTH_CLIENT_ID", "GOOGLE_OAUTH_CLIENT_SECRET"],
        "unlocks": "Approved outreach emails open as Gmail drafts with your resume attached. Without it they open as mailto links.",
        "get": "Your own Google Cloud OAuth client; follow docs/guide/gmail.md, section 'Gmail drafts setup'.",
    },
    {
        "id": "sec-edgar",
        "env": ["PIPELINE_SEC_USER_AGENT"],
        "unlocks": "Company locations from SEC Form D filings for outreach targets.",
        "get": 'No signup: set it to "Your Name you@example.com".',
    },
]


@dataclass(frozen=True)
class Paths:
    root: Path

    @property
    def env(self) -> Path:
        return self.root / ".env"

    @property
    def env_example(self) -> Path:
        return self.root / ".env.example"

    @property
    def profile(self) -> Path:
        return self.root / "config" / "profile.json"

    @property
    def profile_example(self) -> Path:
        return self.root / "config" / "profile.example.json"

    @property
    def overlay(self) -> Path:
        return self.root / "config" / "sources.local.json"

    @property
    def programs(self) -> Path:
        return self.root / "config" / "early_programs.local.json"

    @property
    def legacy_db(self) -> Path:
        return self.root / "data" / "pipeline.db"

    @property
    def platform_db(self) -> Path:
        return self.root / "data" / "platform.db"


# -- .env ------------------------------------------------------------------------


def read_env(path: Path) -> dict[str, str]:
    """The .env as a dict. A repeated key keeps its last line (pipeline_core.config.load_env_file keeps the first)."""
    return dict(iter_env_pairs(path))


def set_env_values(path: Path, updates: dict[str, str], *, overwrite: bool = False) -> list[str]:
    """Write KEY=value lines in place, keeping comments and order; return the keys changed.

    A key or a value with a line break in it would write a second line, so it is refused.
    """
    for key, value in updates.items():
        if re.search(r"[\r\n]", f"{key}{value}"):
            raise ValueError(f"The value for {key or 'a setting'} cannot contain a line break")
    try:
        lines = path.read_text(encoding="utf-8-sig").splitlines()
    except OSError:
        lines = []
    current = read_env(path)
    changed: list[str] = []
    remaining = dict(updates)
    for index, line in enumerate(lines):
        key = line.split("=", 1)[0].strip() if "=" in line and not line.lstrip().startswith("#") else ""
        if key in remaining:
            value = remaining.pop(key)
            if overwrite or not current.get(key):
                lines[index] = f"{key}={value}"
                changed.append(key)
    for key, value in remaining.items():
        lines.append(f"{key}={value}")
        changed.append(key)
    temporary = path.with_name(path.name + ".tmp")
    temporary.write_text("\n".join(lines) + "\n", encoding="utf-8")
    temporary.replace(path)
    if os.name == "posix":
        path.chmod(0o600)
    return changed


# -- commands --------------------------------------------------------------------


def detect_agent_cli() -> str:
    """The research agent to record: Claude Code when installed, else Codex CLI, else "".

    The order matters (CLI_CONFIG lists Claude Code first): Codex cannot be limited to web search, so it does the deep
    search only after the student's opt-in (see init, which says so when Codex is all there is).
    """
    for provider in CLI_CONFIG:
        if cli_available(cli_binary(provider)):
            return provider
    return ""


def init(paths: Paths, *, migrate: bool = True) -> dict[str, Any]:
    report: dict[str, Any] = {"created": [], "kept": [], "generated_secrets": [], "warnings": []}
    if sys.version_info < MIN_PYTHON:
        report["warnings"].append(
            f"Python {sys.version_info.major}.{sys.version_info.minor} is older than the supported "
            f"{MIN_PYTHON[0]}.{MIN_PYTHON[1]}; install a newer Python."
        )

    if paths.env.exists():
        report["kept"].append(".env")
    else:
        shutil.copyfile(paths.env_example, paths.env)
        report["created"].append(".env")
    existing = read_env(paths.env)
    generated = {name: make() for name, make in GENERATED_SECRETS.items() if not existing.get(name)}
    agent = detect_agent_cli()
    extras = {}
    if agent and not existing.get("PIPELINE_OUTREACH_DISCOVERY_PROVIDER"):
        extras["PIPELINE_OUTREACH_DISCOVERY_PROVIDER"] = agent
    if generated or extras:
        set_env_values(paths.env, {**generated, **extras})
    elif os.name == "posix":
        paths.env.chmod(0o600)
    report["generated_secrets"] = sorted(generated)
    report["agent_cli"] = agent or None
    # The same reading the app gives the setting (codex_web_opted_in): '0' or 'no' in .env is not an opt-in.
    if agent == "codex-cli" and not opt_in_value_is_on(existing.get(ALLOW_CODEX_ENV)):
        report["warnings"].append(
            "Only Codex CLI is installed here. Codex cannot be limited to web search, so the deep search and company "
            f"research refuse to use it until you set {ALLOW_CODEX_ENV}=1 in .env (or install Claude Code). Ask the "
            "student; see SETUP.md. Everything else Codex does here, such as drafts and reviews, works without it."
        )

    if paths.profile.exists():
        report["kept"].append("config/profile.json")
    else:
        shutil.copyfile(paths.profile_example, paths.profile)
        report["created"].append("config/profile.json")
    if paths.overlay.exists():
        report["kept"].append("config/sources.local.json")
    else:
        paths.overlay.write_text(json.dumps(EMPTY_OVERLAY, indent=2) + "\n", encoding="utf-8")
        report["created"].append("config/sources.local.json")

    if migrate:
        created_db = not paths.platform_db.exists()
        _ensure_databases(paths)
        (report["created"] if created_db else report["kept"]).append("data/platform.db")
    hooks = enable_personal_data_hooks(paths.root)
    if hooks:
        report["personal_data_hooks"] = hooks
        if hooks.startswith("not enabled"):
            report["warnings"].append(f"Personal data hooks {hooks}")
    return report


def enable_personal_data_hooks(root: Path) -> str:
    """Point git at .githooks/, whose hooks refuse to commit or push personal data.

    Returns "" when this is not a git checkout that ships the hooks.
    """
    if not (root / ".githooks").is_dir() or not (root / ".git").exists():
        return ""

    def git(*args: str) -> subprocess.CompletedProcess:
        return subprocess.run(["git", "-C", str(root), *args], capture_output=True, text=True)

    try:
        current = git("config", "--get", "core.hooksPath").stdout.strip()
        if current == ".githooks":
            return "enabled"
        if current:
            return f"not enabled: core.hooksPath is already {current!r}; run scripts/check_personal_data.py from it"
        return "enabled" if git("config", "core.hooksPath", ".githooks").returncode == 0 else "not enabled: git config failed"
    except OSError:
        return "not enabled: git is not installed"


def _ensure_databases(paths: Paths) -> None:
    from .opportunities.legacy import create_database
    from .opportunities.legacy_sync import migrate_legacy_database

    create_database(paths.legacy_db)
    migrate_legacy_database(paths.legacy_db, paths.platform_db, paths.profile)


REGION_FIELDS = {"name": str, "state_markers": list, "places": list}
PROFILE_TYPES: dict[str, tuple[type, ...]] = {
    "name": (str,),
    "school": (str,),
    "degree": (str,),
    "graduation_year": (int, type(None)),
    "degree_keywords": (list,),
    "preferred_role_types": (list,),
    "preferred_locations": (list,),
    "regions": (list,),
    "out_of_region_penalty": (int,),
    "remote_ok": (bool,),
    "willing_to_relocate": (bool, type(None)),
    "skills": (list,),
    "interest_keywords": (list,),
    "deprioritize_title_keywords": (list,),
    "max_years_experience": (int,),
    "work_authorized_us": (bool, type(None)),
    "us_citizen": (bool, type(None)),
    "requires_sponsorship": (bool, type(None)),
    "hours_per_week": (int, type(None)),
    "available_terms": (list,),
}
ROLE_TYPES = {"internship", "externship", "co-op", "research", "part_time", "early_career", "full_time", "other"}
TERM = re.compile(r"^(spring|summer|fall|winter) 20\d{2}$")


def _is_number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _validate_automation_settings(profile: dict[str, Any], errors: list[str], warnings: list[str]) -> None:
    """The per-student settings Phase 2 automation reads: résumé variants, day counts, score thresholds."""
    variants = profile.get("resume_variants")
    labels: list[str] = []
    if variants is not None and not isinstance(variants, list):
        errors.append("resume_variants should be a list of {\"label\": ..., \"keywords\": [...]} objects")
    for index, entry in enumerate(variants if isinstance(variants, list) else []):
        label = entry.get("label") if isinstance(entry, dict) else None
        if not isinstance(label, str) or not label.strip():
            errors.append(f"resume_variants[{index}].label is required (text)")
            continue
        key = " ".join(label.split()).casefold()
        if key in labels:
            errors.append(f"resume_variants[{index}].label {label!r} is listed twice")
        labels.append(key)
        keywords = entry.get("keywords")
        if not isinstance(keywords, list) or not all(isinstance(word, str) for word in keywords):
            errors.append(f"resume_variants[{index}].keywords should be a list of words")
        elif not [word for word in keywords if word.strip()]:
            warnings.append(f"resume_variants[{index}] has no keywords, so it is only ever used as the default")
    default = profile.get("default_variant")
    if default not in (None, ""):
        if not isinstance(default, str):
            errors.append("default_variant should be the label of one of resume_variants")
        elif " ".join(default.split()).casefold() not in labels:
            warnings.append(f"default_variant {default!r} is not one of the resume_variants labels")
    for key in ("application_follow_up_days", "archive_after_days"):
        value = profile.get(key)
        if value is not None and (isinstance(value, bool) or not isinstance(value, int) or not 1 <= value <= 365):
            errors.append(f"{key} should be a whole number of days from 1 to 365")
    settings = profile.get("automation")
    if settings is None:
        return
    if not isinstance(settings, dict):
        errors.append("automation should be an object such as {\"auto_save_at\": 80, \"auto_pass_below\": 30}")
        return
    for key in ("auto_save_at", "auto_pass_below"):
        value = settings.get(key)
        if value is not None and (not _is_number(value) or not 0 <= value <= 100):
            errors.append(f"automation.{key} should be a score from 0 to 100, or left out")
    save_at, pass_below = settings.get("auto_save_at"), settings.get("auto_pass_below")
    if _is_number(save_at) and _is_number(pass_below) and pass_below > save_at:
        errors.append("automation.auto_pass_below is above automation.auto_save_at, so a role could be both saved and passed")


def _validate_apply_agent_settings(profile: dict[str, Any], errors: list[str], warnings: list[str]) -> None:
    """The per-student Apply for me settings: how the name is written on an application, and the limits."""
    from .apply.runs import DEFAULT_LIMITS, LIMIT_MAXIMUM
    from .student.profile import name_parts_errors

    parts = profile.get("name_parts")
    if parts is not None:
        errors.extend(name_parts_errors(parts))
    settings = profile.get("apply_agent")
    if settings is None:
        return
    if not isinstance(settings, dict):
        errors.append("apply_agent should be an object such as {\"daily_cap\": 5, \"company_days\": 30}")
        return
    for key, value in settings.items():
        if key not in DEFAULT_LIMITS:
            warnings.append(f"apply_agent.{key} is not a setting the app reads; known: {', '.join(DEFAULT_LIMITS)}")
        elif isinstance(value, bool) or not isinstance(value, int) or not 1 <= value <= LIMIT_MAXIMUM[key]:
            errors.append(f"apply_agent.{key} should be a whole number from 1 to {LIMIT_MAXIMUM[key]}, or left out (the default is {DEFAULT_LIMITS[key]})")


def validate_profile(profile: Any) -> dict[str, Any]:
    errors: list[str] = []
    warnings: list[str] = []
    if not isinstance(profile, dict):
        return {"ok": False, "errors": ["config/profile.json must hold a JSON object"], "warnings": [], "missing": []}
    for field, types in PROFILE_TYPES.items():
        if field in profile and not isinstance(profile[field], types):
            # bool is an int subclass; reject it where a number is expected.
            errors.append(f"{field} should be {' or '.join(t.__name__ for t in types)}")
        elif field in profile and int in types and isinstance(profile[field], bool):
            errors.append(f"{field} should be a number, not true/false")
    for index, region in enumerate(profile.get("regions") or []):
        if not isinstance(region, dict):
            errors.append(f"regions[{index}] should be an object")
            continue
        for key, kind in REGION_FIELDS.items():
            if not isinstance(region.get(key), kind) or not region.get(key):
                errors.append(f"regions[{index}].{key} is required ({kind.__name__})")
        if region.get("places") and not region.get("state_markers"):
            warnings.append(f"regions[{index}] places only match alongside a state marker")
    for role in profile.get("preferred_role_types") or []:
        if role not in ROLE_TYPES:
            warnings.append(f"preferred_role_types has unknown value {role!r}; known: {', '.join(sorted(ROLE_TYPES))}")
    for term in profile.get("available_terms") or []:
        if not isinstance(term, str) or not TERM.match(term.lower()):
            errors.append(f"available_terms entry {term!r} should look like 'summer 2027'")
    home = str(profile.get("break_location") or "").strip()
    if home:
        from .outreach.location import student_home

        regions = [region for region in profile.get("regions") or [] if isinstance(region, dict)]
        if not student_home({"break_location": home}, regions):
            warnings.append(
                f"break_location {home!r} is neither one of the regions nor a \"City, ST\"; "
                "outreach emails cannot say the student lives near a company"
            )
    degree = profile.get("degree")
    if isinstance(degree, str) and degree.strip():
        from .opportunities.legacy import degree_levels

        if not degree_levels(degree):
            warnings.append(
                f"degree {degree!r} names no level such as B.S., M.S., or Ph.D., so a posting whose title "
                "asks for a degree level is not adjusted"
            )
    if profile.get("requires_sponsorship") is True and profile.get("work_authorized_us") is True:
        warnings.append("requires_sponsorship and work_authorized_us are both true; confirm with the student")
    _validate_automation_settings(profile, errors, warnings)
    _validate_apply_agent_settings(profile, errors, warnings)
    from .student.profile import COMPLETENESS_FIELDS, is_answered

    missing = [field for field in COMPLETENESS_FIELDS if not is_answered(profile.get(field))]
    return {"ok": not errors, "errors": errors, "warnings": warnings, "missing": missing}


def status(paths: Paths) -> dict[str, Any]:
    env = {**read_env(paths.env), **{key: value for key, value in os.environ.items() if key in _ENV_NAMES}}
    integrations = []
    for item in INTEGRATIONS:
        if "cli" in item:
            configured = bool(shutil.which(item["cli"]))
        else:
            configured = all(env.get(name) for name in item["env"])
        entry = {key: item[key] for key in ("id", "unlocks", "get") if key in item}
        entry["configured"] = configured
        if configured and item.get("then"):
            entry["then"] = item["then"]
        integrations.append(entry)

    profile_report: dict[str, Any] = {"exists": paths.profile.exists()}
    if paths.profile.exists():
        try:
            profile_report.update(validate_profile(json.loads(paths.profile.read_text(encoding="utf-8"))))
        except ValueError as exc:
            profile_report.update(ok=False, errors=[f"invalid JSON: {exc}"])

    sources_report: dict[str, Any] = {"overlay_exists": paths.overlay.exists()}
    try:
        from .opportunities.legacy import load_sources

        merged = load_sources(paths.root / "config" / "sources.json", paths.overlay)
        enabled = [source for source in merged["ats_sources"] if source.get("enabled", True)]
        sources_report["enabled"] = len(enabled)
        sources_report["needs_keys"] = sorted(
            f'{source["kind"]}:{source.get("id", "")}'
            for source in enabled
            if (source["kind"] == "usajobs" and not env.get("USAJOBS_API_KEY"))
            or (source["kind"] == "adzuna" and not (env.get("ADZUNA_APP_ID") and env.get("ADZUNA_APP_KEY")))
        )
    except (SystemExit, OSError, ValueError, KeyError) as exc:
        sources_report["error"] = str(exc)

    return {
        "python": ".".join(map(str, sys.version_info[:3])),
        "programs": programs_report(paths),
        "python_ok": sys.version_info >= MIN_PYTHON,
        "env_exists": paths.env.exists(),
        "sign_in_token": bool(env.get("PIPELINE_WEB_TOKEN")),
        "database": paths.platform_db.exists(),
        "profile": profile_report,
        "sources": sources_report,
        "integrations": integrations,
        "next": _next_steps(paths, env, profile_report),
    }


_ENV_NAMES = {name for item in INTEGRATIONS for name in item.get("env", [])} | set(GENERATED_SECRETS)


def _next_steps(paths: Paths, env: dict[str, str], profile: dict[str, Any]) -> list[str]:
    steps = []
    if not paths.env.exists() or not env.get("PIPELINE_WEB_TOKEN") or not paths.platform_db.exists():
        steps.append("python -m opportunity_app.setup init")
    if profile.get("errors"):
        steps.append("Fix config/profile.json: " + "; ".join(profile["errors"]))
    elif profile.get("missing"):
        steps.append("Interview the student for: " + ", ".join(profile["missing"]))
    if not steps and not paths.programs.exists():
        steps.append("Research programs for the student's stage: SETUP.md, \"Programs for your stage\"")
    if not steps:
        steps.append("python pipeline.py run, then python -m opportunity_app.launch open")
    return steps


def programs_report(paths: Paths) -> dict[str, Any]:
    """Check config/early_programs.local.json, the list behind the Programs tab."""
    from .opportunities.early_programs import load_programs

    loaded = load_programs(paths.programs)
    return {
        "exists": loaded["configured"],
        "ok": loaded["configured"] and not loaded["error"] and not loaded["problems"],
        "label": loaded["label"],
        "audience": loaded["audience"],
        "checked_on": loaded["checked_on"],
        "count": len(loaded["programs"]),
        "error": loaded["error"],
        "problems": loaded["problems"],
    }


def _read_piped_line() -> str:
    """One piped line, read as bytes so a UTF-8 byte-order mark is dropped whatever the console code page.

    Windows PowerShell 5.1 starts what it pipes to a program with EF BB BF, and a default Windows
    Python decodes a pipe as cp1252, which turns the mark into "ï»¿" that no strip() removes.
    """
    stream = getattr(sys.stdin, "buffer", None)
    if stream is None:
        return sys.stdin.readline()
    line = stream.readline()
    try:
        return line.decode("utf-8-sig")
    except UnicodeDecodeError:
        return line.decode(sys.stdin.encoding or "utf-8")


def set_key(paths: Paths, name: str, value: str | None = None) -> str:
    if not KEY_NAME.match(name):
        raise SystemExit(f"{name!r} is not an environment variable name")
    if value is None:
        value = getpass.getpass(f"{name} (input hidden): ") if sys.stdin.isatty() else _read_piped_line()
    value = value.lstrip("﻿").strip()
    if not value:
        raise SystemExit("No value given; nothing changed.")
    if any(character in value for character in "\r\n"):
        raise SystemExit("The value must be one line.")
    if not paths.env.exists():
        shutil.copyfile(paths.env_example, paths.env)
    set_env_values(paths.env, {name: value}, overwrite=True)
    return f"Saved {name} to .env."


def set_password(paths: Paths) -> str:
    """Choose or reset the username and password for the sign-in page, typed here and never shown."""
    from contextlib import closing

    from .accounts.auth import owner_sign_in, set_owner_sign_in
    from .core.database import connect_product

    if not sys.stdin.isatty():
        raise SystemExit("Run this yourself in a terminal: it asks for the password without showing it.")
    target = os.environ.get("DATABASE_URL") or read_env(paths.env).get("DATABASE_URL") or paths.platform_db
    if target == paths.platform_db and not paths.platform_db.exists():
        raise SystemExit("There is no database yet; run `python -m opportunity_app.setup init` first.")
    with closing(connect_product(target)) as conn:
        current = owner_sign_in(conn)["username"]
        username = input(f"Username [{current}]: " if current else "Username: ").strip() or current
        password = getpass.getpass("New password (12+ characters, upper and lower case, a number): ")
        if getpass.getpass("New password again: ") != password:
            raise SystemExit("The two passwords do not match; nothing changed.")
        try:
            saved = set_owner_sign_in(conn, username, password, reset=True)
        except ValueError as exc:
            raise SystemExit(f"{exc}; nothing changed.") from exc
    return f"Saved. Sign in as {saved['username']}."


def _print(report: Any, as_json: bool) -> None:
    if as_json:
        print(json.dumps(report, indent=2))
        return
    if isinstance(report, str):
        print(report)
        return
    for key, value in report.items():
        print(f"{key}: {json.dumps(value) if not isinstance(value, str) else value}")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--json", action="store_true", help="Machine-readable output")
    sub = parser.add_subparsers(dest="command", required=True)
    init_parser = sub.add_parser("init", help="Create .env, profile, source overlay, and databases")
    init_parser.add_argument("--no-migrate", action="store_true", help="Skip creating the databases")
    sub.add_parser("status", help="Report configuration and optional integrations")
    sub.add_parser("validate", help="Check config/profile.json")
    sub.add_parser("programs", help="Check config/early_programs.local.json")
    sub.add_parser("set-password", help="Choose or reset the username and password for the sign-in page")
    key_parser = sub.add_parser("set-key", help="Store one secret in .env (reads it hidden, or from stdin)")
    key_parser.add_argument("name")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    paths = Paths(ROOT)
    if args.command == "init":
        _print(init(paths, migrate=not args.no_migrate), args.json)
        return 0
    if args.command == "status":
        _print(status(paths), args.json)
        return 0
    if args.command == "validate":
        if not paths.profile.exists():
            raise SystemExit("config/profile.json does not exist; run `python -m opportunity_app.setup init`.")
        try:
            report = validate_profile(json.loads(paths.profile.read_text(encoding="utf-8")))
        except ValueError as exc:
            report = {"ok": False, "errors": [f"invalid JSON: {exc}"], "warnings": [], "missing": []}
        _print(report, args.json)
        return 0 if report["ok"] else 1
    if args.command == "programs":
        report = programs_report(paths)
        _print(report, args.json)
        return 0 if report["ok"] else 1
    if args.command == "set-password":
        _print(set_password(paths), args.json)
        return 0
    _print(set_key(paths, args.name), args.json)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
