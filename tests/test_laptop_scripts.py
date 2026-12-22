"""Checks on scripts/*.ps1, the laptop side of the daily update. Offline.

The scripts are not executed here (they would scrape and push). The text is
checked for the paths, commands and task settings the README promises, and,
when PowerShell is installed, each file is run through PowerShell's parser.
"""
from __future__ import annotations

import re
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
SCRIPTS = ROOT / "scripts"
DAILY = SCRIPTS / "daily_update.ps1"
INSTALL = SCRIPTS / "install_task.ps1"
UNINSTALL = SCRIPTS / "uninstall_task.ps1"
ALL = [DAILY, INSTALL, UNINSTALL]
TASK_NAME = "semi-jobs daily update"


def text(path: Path) -> str:
    return path.read_text(encoding="utf-8")


@pytest.mark.parametrize("path", ALL, ids=lambda p: p.name)
def test_exists_and_ascii(path):
    # Windows PowerShell 5.1 reads a BOM-less script as ANSI, so non-ASCII
    # characters would be garbled.
    assert path.is_file()
    assert text(path).isascii()


def test_daily_runs_the_scraper_from_the_repo_venv():
    t = text(DAILY)
    assert "Split-Path -Parent $PSScriptRoot" in t                  # repo = scripts\..
    assert "Set-Location -LiteralPath $RepoRoot" in t
    assert r"'.venv\Scripts\python.exe'" in t
    assert "-ArgumentList '-m', 'scraper'" in t
    assert "logs" in t and "'daily_update.log'" in t
    assert "$MaxLogLines = 2000" in t


def test_daily_git_flow():
    t = text(DAILY)
    assert "$Branch     = 'main'" in t
    assert "$DataPaths  = @('site/data', 'state')" in t
    assert "[string]$Remote = 'origin'" in t
    assert "@('pull', '-q', '--rebase', '--autostash', $Remote, $Branch)" in t
    assert "@('rebase', '--abort')" in t                   # a conflicted pull is undone
    assert '$CommitMsg  = "data: $Today"' in t
    assert "Get-Date -Format 'yyyy-MM-dd'" in t
    # commit only the data paths, even if other files are staged
    assert "@('add', '-A', '--') + $DataPaths" in t
    assert "@('commit', '-q', '-m', $CommitMsg, '--') + $DataPaths" in t
    # push local main explicitly, never whatever HEAD happens to be
    assert '$refspec = "${BranchRef}:${BranchRef}"' in t
    assert "@('push', '-q', $Remote, $refspec)" in t
    assert "HEAD:$Branch" not in t
    # no bot identity: the user's own git config is used
    assert "@('config'" not in t and "git config" not in t and "github-actions" not in t


def test_daily_skips_when_already_done_today():
    t = text(DAILY)
    assert "$s.StartsWith($CommitMsg)" in t
    main = t[t.index("function Invoke-Main"):]
    # the skip check comes before the pull and the scrape
    assert main.index("Test-DataCommitToday") < main.index("Invoke-Pull") < main.index("Start-Process")


def test_daily_failed_scrape_restores_and_does_not_commit():
    t = text(DAILY)
    restore = t[t.index("function Restore-Data"):]
    restore = restore[: restore.index("\n}")]
    assert "git checkout HEAD -- $p" in restore             # from HEAD, not the index
    assert "git reset -q -- @DataPaths" in restore
    assert "git clean -fdq -- @DataPaths" in restore
    main = t[t.index("function Invoke-Main"):]
    fail = main.index("if ($exit -ne 0)")
    block = main[fail: main.index("\n    }", fail)]
    assert "Restore-Data" in block and "return 1" in block
    assert fail < main.index("'commit'")
    assert "$ScrapeTimeoutMinutes = 40" in t                 # killed before the 1 h task limit


def test_daily_publishes_only_data_commits():
    t = text(DAILY)
    assert "$CodePaths  = @('scraper', 'config')" in t
    assert "\"$Remote/$Branch..$BranchRef\"" in t
    assert "StartsWith('data: ')" in t
    push = t[t.index("function Invoke-Push"):]
    push = push[: push.index("\n}")]
    assert push.index("Invoke-Fetch") < push.index("Test-OnlyDataUnpushed") < push.index("'push'")
    check = t[t.index("function Test-OnlyDataUnpushed"):]
    check = check[: check.index("\n}")]
    assert "'--name-only'" in check and "'--merges'" in check
    assert "StartsWith('site/data/')" in check and "StartsWith('state/')" in check
    main = t[t.index("function Invoke-Main"):]
    # refuse before scraping; re-check the branch after the scrape, before committing
    assert main.index("Test-OnlyDataUnpushed") < main.index("$CodePaths") < main.index("Start-Process")
    after = main[main.index("Start-Process"):]
    assert after.index("Test-OnMain") < after.index("'commit'")


def test_daily_sets_the_env_vars_the_scraper_reads():
    t = text(DAILY)
    from scraper import http
    repo = re.search(r"\$env:SEMI_JOBS_REPO_URL = '([^']+)'", t).group(1)
    site = re.search(r"\$env:SEMI_JOBS_SITE_URL = '([^']+)'", t).group(1)
    assert repo == "https://github.com/NguyenDangDrexel/semi-jobs"
    assert site == "https://nguyendangdrexel.github.io/semi-jobs/"
    assert "SEMI_JOBS_REPO_URL" in (ROOT / "scraper" / "http.py").read_text(encoding="utf-8")
    assert "SEMI_JOBS_SITE_URL" in (ROOT / "scraper" / "export.py").read_text(encoding="utf-8")
    assert http.REPO_URL  # module still exposes it


def test_install_task_settings():
    t = text(INSTALL)
    assert f"$TaskName = '{TASK_NAME}'" in t
    assert "[string]$At = '07:00'" in t
    assert "New-ScheduledTaskTrigger -Daily -At $At" in t
    assert "ToString('yyyy-MM-ddTHH:mm:ss')" in t          # local time, no fixed UTC offset
    for flag in ("-StartWhenAvailable", "-RunOnlyIfNetworkAvailable",
                 "-ExecutionTimeLimit (New-TimeSpan -Hours 1)", "-MultipleInstances IgnoreNew",
                 "-AllowStartIfOnBatteries", "-DontStopIfGoingOnBatteries"):
        assert flag in t, flag
    assert "-LogonType Interactive" in t                   # no stored password
    assert "-RunLevel Limited" in t
    assert "-Execute 'powershell.exe'" in t
    assert "-NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -File `\"$Script`\"" in t
    assert "Join-Path $PSScriptRoot 'daily_update.ps1'" in t
    assert "Register-ScheduledTask" in t and "-Force" in t
    assert "Get-ScheduledTaskInfo" in t


def test_uninstall_task():
    t = text(UNINSTALL)
    assert f"$TaskName = '{TASK_NAME}'" in t
    assert "Unregister-ScheduledTask -TaskName $TaskName -Confirm:$false" in t


def test_logs_are_ignored():
    lines = (ROOT / ".gitignore").read_text(encoding="utf-8").split()
    assert "logs/" in lines


def _powershell() -> str | None:
    return shutil.which("powershell") or shutil.which("pwsh")


@pytest.mark.skipif(_powershell() is None, reason="PowerShell not installed")
@pytest.mark.parametrize("path", ALL, ids=lambda p: p.name)
def test_powershell_parses(path):
    quoted = "'" + str(path).replace("'", "''") + "'"
    cmd = ("& { $e = $null; $t = $null; "
           "[void][System.Management.Automation.Language.Parser]::ParseFile($args[0], [ref]$t, [ref]$e); "
           "$e | ForEach-Object { $_.ToString() }; exit $e.Count } " + quoted)
    res = subprocess.run([_powershell(), "-NoProfile", "-NonInteractive", "-Command", cmd],
                         capture_output=True, text=True, timeout=120)
    assert res.returncode == 0, res.stdout + res.stderr


# ---------------------------------------------------------------------------
# Behaviour: run daily_update.ps1 against a temporary repo whose `origin` is a
# local bare repo, with a stub `scraper` package (python -m scraper resolves it
# from the temp repo). Windows only: the script is for Windows PowerShell, and
# CI (ubuntu) must not depend on it. Nothing touches the real repo or network.
# ---------------------------------------------------------------------------

STUB_MAIN = '''\
import json, os, subprocess, sys, time
from pathlib import Path
mark = os.environ.get("STUB_MARK")
if mark:
    Path(mark).write_text("ran", encoding="utf-8")
Path("site/data/status.json").write_text(json.dumps({"t": time.time_ns()}), encoding="utf-8")
if os.environ.get("STUB_FAIL"):
    sys.exit(3)
Path("state/seen.json").write_text(json.dumps({"t": time.time_ns()}), encoding="utf-8")
if os.environ.get("STUB_SWITCH_BRANCH"):
    subprocess.run(["git", "checkout", "-q", "-b", "other"], check=True)
print("stub scraper done")
'''

DAY = "2030-01-15"
win_ps = pytest.mark.skipif(
    __import__("sys").platform != "win32" or shutil.which("powershell") is None,
    reason="Windows PowerShell only")


class Sandbox:
    def __init__(self, tmp: Path):
        self.tmp = tmp
        self.remote = tmp / "remote.git"
        self.repo = tmp / "repo"
        self.mark = tmp / "scraper_ran"
        gitconfig = tmp / "gitconfig"
        gitconfig.write_text("", encoding="utf-8")
        import os
        self.env = {**os.environ, "GIT_CONFIG_GLOBAL": str(gitconfig), "GIT_CONFIG_NOSYSTEM": "1",
                    "PYTHONDONTWRITEBYTECODE": "1", "STUB_MARK": str(self.mark)}
        for k in ("STUB_FAIL", "STUB_SWITCH_BRANCH", "GIT_DIR", "GIT_WORK_TREE"):
            self.env.pop(k, None)
        self.git("init", "-q", "--bare", "-b", "main", str(self.remote), cwd=tmp)
        self.git("init", "-q", "-b", "main", str(self.repo), cwd=tmp)
        self.git("config", "user.name", "Test User")
        self.git("config", "user.email", "test@example.invalid")
        self.write("scraper/__init__.py", "")
        self.write("scraper/__main__.py", STUB_MAIN)
        self.write("config/companies.yaml", "[]\n")
        self.write("site/data/status.json", "{}\n")
        self.write("state/seen.json", "{}\n")
        self.write(".gitignore", "logs/\n__pycache__/\n")
        self.git("add", "-A")
        self.git("commit", "-q", "-m", "initial")
        self.git("remote", "add", "origin", str(self.remote))
        self.git("push", "-q", "-u", "origin", "main")

    def write(self, rel: str, content: str) -> None:
        p = self.repo / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(content, encoding="utf-8")

    def git(self, *args: str, cwd: Path | None = None) -> str:
        res = subprocess.run(["git", *args], cwd=cwd or self.repo, env=self.env,
                             capture_output=True, text=True, timeout=60)
        assert res.returncode == 0, (args, res.stdout, res.stderr)
        return res.stdout.strip()

    def remote_subjects(self) -> list[str]:
        return self.git("--git-dir", str(self.remote), "log", "--format=%s", "main").splitlines()

    def remote_branches(self) -> list[str]:
        return self.git("--git-dir", str(self.remote), "for-each-ref", "--format=%(refname)").splitlines()

    def run(self, *extra: str, **env: str) -> subprocess.CompletedProcess:
        import sys
        e = {**self.env, **env}
        cmd = ["powershell", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
               "-File", str(DAILY), "-RepoRoot", str(self.repo), "-Python", sys.executable,
               "-Today", DAY, *extra]
        return subprocess.run(cmd, cwd=self.tmp, env=e, capture_output=True, text=True, timeout=300)

    def log(self) -> str:
        return (self.repo / "logs" / "daily_update.log").read_text(encoding="utf-8-sig")


@pytest.fixture
def sandbox(tmp_path):
    return Sandbox(tmp_path)


@win_ps
def test_run_pushes_only_the_data_commit(sandbox):
    res = sandbox.run()
    assert res.returncode == 0, sandbox.log()
    assert sandbox.mark.exists()
    assert sandbox.remote_subjects() == [f"data: {DAY}", "initial"]
    files = sandbox.git("--git-dir", str(sandbox.remote), "show", "--name-only", "--format=", "main")
    assert sorted(files.splitlines()) == ["site/data/status.json", "state/seen.json"]
    assert sandbox.git("status", "--porcelain", "--", "site/data", "state") == ""
    log = sandbox.log()
    assert "RemoteException" not in log and "\x1b" not in log and "[K" not in log


@win_ps
def test_unpushed_non_data_commit_refuses(sandbox):
    sandbox.write("config/companies.yaml", "[] # wip\n")
    sandbox.git("commit", "-q", "-am", "wip: local code change")
    res = sandbox.run()
    assert res.returncode == 1
    assert "unpushed non-data commits" in sandbox.log()
    assert not sandbox.mark.exists()                       # did not scrape
    assert sandbox.remote_subjects() == ["initial"]        # pushed nothing


@win_ps
def test_branch_switched_during_scrape_pushes_nothing(sandbox):
    res = sandbox.run(STUB_SWITCH_BRANCH="1")
    assert res.returncode == 1
    assert sandbox.mark.exists()
    assert sandbox.remote_subjects() == ["initial"]
    assert sandbox.remote_branches() == ["refs/heads/main"]
    assert sandbox.git("log", "--format=%s", "main").splitlines() == ["initial"]
    assert sandbox.git("status", "--porcelain", "--", "site/data", "state") == ""


@win_ps
def test_dirty_scraper_code_refuses(sandbox):
    sandbox.write("scraper/__init__.py", "# half edited\n")
    res = sandbox.run()
    assert res.returncode == 1
    assert "uncommitted changes in scraper/ or config/" in sandbox.log()
    assert not sandbox.mark.exists()
    assert sandbox.remote_subjects() == ["initial"]


@win_ps
def test_already_done_today_skips(sandbox):
    sandbox.write("state/seen.json", '{"x": 1}\n')
    sandbox.git("commit", "-q", "-am", f"data: {DAY}")
    sandbox.git("push", "-q", "origin", "main")
    res = sandbox.run()
    assert res.returncode == 0
    assert "Skipping" in sandbox.log()
    assert not sandbox.mark.exists()
    assert sandbox.remote_subjects() == [f"data: {DAY}", "initial"]


@win_ps
def test_already_done_today_pushes_pending_data_commit(sandbox):
    sandbox.write("state/seen.json", '{"x": 1}\n')
    sandbox.git("commit", "-q", "-am", f"data: {DAY}")      # committed, never pushed
    res = sandbox.run()
    assert res.returncode == 0, sandbox.log()
    assert not sandbox.mark.exists()
    assert sandbox.remote_subjects() == [f"data: {DAY}", "initial"]


@win_ps
def test_scraper_crash_restores_and_pushes_nothing(sandbox):
    res = sandbox.run(STUB_FAIL="1")
    assert res.returncode == 1
    assert "scraper failed (exit 3)" in sandbox.log()
    assert sandbox.remote_subjects() == ["initial"]
    assert sandbox.git("status", "--porcelain", "--", "site/data", "state") == ""


@win_ps
def test_data_subject_on_a_code_change_refuses(sandbox):
    # The subject alone is not enough: the commit must touch only data paths.
    sandbox.write("scraper/__init__.py", "# code change\n")
    sandbox.git("commit", "-q", "-am", "data: tweak scraper")
    res = sandbox.run()
    assert res.returncode == 1
    assert "change files outside site/data/ and state/: scraper/__init__.py" in sandbox.log()
    assert not sandbox.mark.exists()
    assert sandbox.remote_subjects() == ["initial"]


@win_ps
def test_already_done_today_fetches_before_the_data_only_check(sandbox):
    # The remote-tracking ref says a code commit is already pushed, but the
    # remote was rewound since. Without a fetch the code commit would ride
    # along with today's pending data commit.
    sandbox.write("config/companies.yaml", "[] # code X\n")
    sandbox.git("commit", "-q", "-am", "feat: code X")
    sandbox.git("push", "-q", "origin", "main")
    first = sandbox.git("rev-list", "--max-parents=0", "HEAD")
    sandbox.git("--git-dir", str(sandbox.remote), "update-ref", "refs/heads/main", first)
    sandbox.write("state/seen.json", '{"x": 1}\n')
    sandbox.git("commit", "-q", "-am", f"data: {DAY}")
    res = sandbox.run()
    assert res.returncode == 1
    assert "unpushed non-data commits on main: feat: code X" in sandbox.log()
    assert not sandbox.mark.exists()
    assert sandbox.remote_subjects() == ["initial"]
