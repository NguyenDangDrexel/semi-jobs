"""Checks on .github/workflows/update.yml. Offline.

The daily scrape runs on the owner's laptop (scripts/daily_update.ps1); the
workflow only tests and deploys, on push to main (including the laptop's
`data: YYYY-MM-DD` commits) and on manual dispatch.
"""
from __future__ import annotations

import re
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parent.parent
WORKFLOW = ROOT / ".github" / "workflows" / "update.yml"


@pytest.fixture(scope="module")
def wf() -> dict:
    return yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))


def triggers(wf: dict) -> dict:
    # PyYAML (YAML 1.1) reads the bare key `on` as the boolean True.
    return wf.get("on", wf.get(True))


def steps(job: dict) -> list[dict]:
    return job.get("steps") or []


def step(job: dict, name_part: str) -> dict:
    found = [s for s in steps(job) if name_part.lower() in str(s.get("name", "")).lower()]
    assert len(found) == 1, f"expected one step named like {name_part!r}"
    return found[0]


def uses(job: dict) -> dict[str, str]:
    """action name -> version for every `uses:` step."""
    out = {}
    for s in steps(job):
        if "uses" in s:
            name, _, ver = s["uses"].partition("@")
            out[name] = ver
    return out


def all_runs(wf: dict) -> str:
    return "\n".join(str(s.get("run", "")) for job in wf["jobs"].values() for s in steps(job))


def test_triggers_push_and_manual_only(wf):
    on = triggers(wf)
    assert set(on) == {"push", "workflow_dispatch"}
    assert "schedule" not in on          # the laptop schedules the scrape
    assert on["push"]["branches"] == ["main"]
    assert "paths" not in on["push"] and "paths-ignore" not in on["push"]


def test_permissions_and_concurrency(wf):
    # Nothing is pushed from the workflow any more: read-only contents.
    assert wf["permissions"] == {"contents": "read", "pages": "write", "id-token": "write"}
    assert wf["concurrency"]["group"]
    assert wf["concurrency"]["cancel-in-progress"] is False
    # queue: max keeps every pending run; the default (single) lets a newer
    # pending run cancel an older one.
    assert wf["concurrency"]["queue"] == "max"
    assert wf["jobs"]["build"]["timeout-minutes"] == 30


def test_official_actions_pinned_to_a_major(wf):
    jobs = wf["jobs"]
    actions = {**uses(jobs["build"]), **uses(jobs["deploy"])}
    for name in ("actions/checkout", "actions/setup-python", "actions/configure-pages",
                 "actions/upload-pages-artifact", "actions/deploy-pages"):
        assert name in actions, name
        assert re.fullmatch(r"v\d+", actions[name]), f"{name}@{actions[name]}"


def test_build_steps_in_order(wf):
    build = wf["jobs"]["build"]
    names = [str(s.get("name", "")) for s in steps(build)]
    order = ["Check out", "Set up Python", "Install", "tests", "Configure Pages", "Upload"]
    idx = [next(i for i, n in enumerate(names) if part.lower() in n.lower()) for part in order]
    assert idx == sorted(idx), names

    py = step(build, "Set up Python")["with"]
    assert str(py["python-version"]) == "3.12"
    assert py["cache"] == "pip"
    install = step(build, "Install")["run"]
    assert "-r requirements.txt" in install
    # tracker tests run in CI too, else a merged tracker would block every deploy
    assert "-r requirements-tracker.txt" in install
    assert set(py["cache-dependency-path"].split()) == {"requirements.txt",
                                                        "requirements-tracker.txt"}
    assert "pytest" in step(build, "tests")["run"]
    assert step(build, "Upload")["with"]["path"] == "site"

    deploy = wf["jobs"]["deploy"]
    assert deploy["needs"] == "build"
    assert deploy["environment"]["name"] == "github-pages"


def test_never_scrapes_or_pushes(wf):
    assert set(wf["jobs"]) == {"build", "deploy"}   # no keepalive job
    runs = all_runs(wf)
    assert "python -m scraper" not in runs
    assert "git push" not in runs and "git commit" not in runs
    for job in wf["jobs"].values():
        for s in steps(job):
            assert "scrape" not in str(s.get("name", "")).lower(), s


def test_data_commits_deploy(wf):
    # The laptop's "data: YYYY-MM-DD" pushes must deploy: no job or step may
    # skip them (the old loop guard on the commit message is gone).
    text = WORKFLOW.read_text(encoding="utf-8")
    assert "head_commit" not in text
    for job in wf["jobs"].values():
        assert "if" not in job, job
        for s in steps(job):
            assert "if" not in s, s


def test_checkout_takes_branch_tip(wf):
    # A run that waited in the queue must deploy the newest data commit.
    checkout = step(wf["jobs"]["build"], "Check out")
    assert checkout["with"]["ref"] == "${{ github.ref }}"


def test_no_secrets_used():
    text = WORKFLOW.read_text(encoding="utf-8")
    assert "secrets." not in text
