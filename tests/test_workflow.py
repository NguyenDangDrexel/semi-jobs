"""Checks on .github/workflows/update.yml (SCRAPER_SPEC.md section 11). Offline."""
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


def test_triggers(wf):
    on = triggers(wf)
    assert on["schedule"] == [{"cron": "17 11 * * *"}]
    assert "workflow_dispatch" in on
    assert on["push"]["branches"] == ["main"]


def test_permissions_and_concurrency(wf):
    assert wf["permissions"] == {"contents": "write", "pages": "write", "id-token": "write"}
    assert wf["concurrency"]["group"]
    assert wf["concurrency"]["cancel-in-progress"] is False
    # queue: max keeps every pending run; the default (single) lets a newer
    # pending run cancel an older one, which could drop a scheduled scrape.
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
    order = ["Check out", "Set up Python", "Install", "tests", "Scrape", "Commit",
             "Restore", "Configure Pages", "Upload"]
    idx = [next(i for i, n in enumerate(names) if part.lower() in n.lower()) for part in order]
    assert idx == sorted(idx), names

    py = step(build, "Set up Python")["with"]
    assert str(py["python-version"]) == "3.12"
    assert py["cache"] == "pip"
    assert "requirements.txt" in step(build, "Install")["run"]
    assert "pytest" in step(build, "tests")["run"]
    assert step(build, "Upload")["with"]["path"] == "site"


def test_scrape_not_on_push_and_failure_does_not_block_deploy(wf):
    build = wf["jobs"]["build"]
    scrape = step(build, "Scrape")
    assert scrape["run"].strip() == "python -m scraper"
    assert "github.event_name != 'push'" in scrape["if"]
    assert scrape["continue-on-error"] is True
    assert scrape["timeout-minutes"] < build["timeout-minutes"]
    assert build["outputs"]["scrape"] == "${{ steps.scrape.outcome }}"

    commit = step(build, "Commit")
    assert "steps.scrape.outcome == 'success'" in commit["if"]
    assert "github.event_name != 'push'" in commit["if"]

    deploy = wf["jobs"]["deploy"]
    assert deploy["needs"] == "build"
    assert deploy["environment"]["name"] == "github-pages"
    report = step(deploy, "failed scrape")
    assert "needs.build.outputs.scrape == 'failure'" in report["if"]
    assert "exit 1" in report["run"]


def test_checkout_takes_branch_tip(wf):
    # A run queued behind a scrape must see that run's data commit.
    checkout = step(wf["jobs"]["build"], "Check out")
    assert checkout["with"]["ref"] == "${{ github.ref }}"


def test_failed_scrape_restores_committed_data(wf):
    build = wf["jobs"]["build"]
    restore = step(build, "Restore")
    assert restore["if"] == "steps.scrape.outcome == 'failure'"
    assert 'git checkout -- "$d"' in restore["run"]
    assert "for d in site/data state" in restore["run"]
    assert "git clean -fdq site/data state" in restore["run"]


def test_commit_step(wf):
    run = step(wf["jobs"]["build"], "Commit")["run"]
    assert 'user.name "github-actions[bot]"' in run
    assert "41898282+github-actions[bot]@users.noreply.github.com" in run
    assert "git add -A site/data state" in run
    assert "git diff --cached --quiet" in run          # commit only if changed
    assert 'git commit -m "data: $(date -u +%Y-%m-%d)"' in run
    assert "git push" in run
    # no fetch/rebase after the last failed push attempt
    loop = run[run.index("for attempt in 1 2 3"):]
    assert loop.index('if [ "$attempt" -eq 3 ]') < loop.index("git fetch")


def test_bot_data_commits_do_not_retrigger(wf):
    cond = " ".join(wf["jobs"]["build"]["if"].split())
    assert "github.event_name != 'push'" in cond
    assert "startsWith(github.event.head_commit.message, 'data: ')" in cond


def test_env_passes_repo_url_to_user_agent(wf):
    env = wf["jobs"]["build"]["env"]
    assert env["SEMI_JOBS_REPO_URL"] == "${{ github.server_url }}/${{ github.repository }}"
    assert "SEMI_JOBS_SITE_URL" in env
    # the names must match what the scraper reads
    assert "SEMI_JOBS_REPO_URL" in (ROOT / "scraper" / "http.py").read_text(encoding="utf-8")
    assert "SEMI_JOBS_SITE_URL" in (ROOT / "scraper" / "export.py").read_text(encoding="utf-8")


def test_keepalive_only_on_schedule_and_least_privilege(wf):
    job = wf["jobs"]["keepalive"]
    assert job["if"] == "github.event_name == 'schedule'"
    assert job["permissions"] == {"actions": "write"}
    s = steps(job)[0]
    assert s["continue-on-error"] is True
    assert "actions/workflows/update.yml/enable" in s["run"]


def test_no_secrets_used():
    text = WORKFLOW.read_text(encoding="utf-8")
    assert "secrets." not in text
