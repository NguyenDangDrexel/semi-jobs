<#
.SYNOPSIS
  Daily semi-jobs update on this laptop: pull, scrape, commit "data: YYYY-MM-DD", push.

.DESCRIPTION
  Run by the Windows Scheduled Task "semi-jobs daily update"
  (scripts\install_task.ps1), or by hand:
      powershell -NoProfile -ExecutionPolicy Bypass -File scripts\daily_update.ps1
  The push to main starts the GitHub workflow, which tests and deploys the site.

  This job runs unattended, so it only ever publishes data commits:
   0. It refuses (exit 1, nothing scraped or pushed) when the repo is not on
      main, a rebase/merge/cherry-pick is in progress, local main has unpushed
      commits that are not "data: ..." commits, or scraper\ or config\ have
      uncommitted changes.
   1. Skip (exit 0) if today's "data: <today>" commit is already in HEAD's
      history (a catch-up run after wake must not scrape twice). If data
      commits are waiting to be pushed, push them.
   2. Throw away uncommitted changes in site\data and state (left by a killed
      run or a manual run; the full run rewrites them anyway).
   3. git pull --rebase --autostash (retried on network errors).
   4. <python> -m scraper (killed after 40 minutes). Non-zero exit or
      timeout: restore site\data and state from HEAD, log, exit 1.
   5. Check again that the repo is on main with nothing in progress (you may
      have switched branches during the scrape; then: restore, exit 1).
      If site\data or state changed: commit only those paths as
      "data: <today>" with your normal git identity and push
      refs/heads/main:refs/heads/main (on rejection: pull --rebase, push once more).
   Before every push (also step 1's): git fetch <remote> main, then refuse
   unless every unpushed commit on main is a "data: " commit, none is a
   merge, and together they change only files under site\data and state.

  Log: logs\daily_update.log (kept to the last 2000 lines).
  Exit code: 0 = done or skipped, 1 = failed or refused (see the log).
  Windows PowerShell 5.1 compatible; keep this file ASCII-only.

  -RepoRoot, -Python, -Remote and -Today exist for tests
  (tests\test_laptop_scripts.py runs this script against a temporary repo).
#>
[CmdletBinding()]
param(
    [switch]$Force,           # scrape even if today's data commit already exists
    [string]$RepoRoot = '',   # default: the folder above scripts\
    [string]$Python = '',     # default: <repo>\.venv\Scripts\python.exe
    [string]$Remote = 'origin',
    [string]$Today = ''       # default: today's local date, yyyy-MM-dd
)

$ErrorActionPreference = 'Continue'   # native git/python write to stderr; check exit codes instead
Set-StrictMode -Version 2.0

if (-not $RepoRoot) { $RepoRoot = Split-Path -Parent $PSScriptRoot }
$RepoRoot   = (Resolve-Path -LiteralPath $RepoRoot).Path
if (-not $Python) { $Python = Join-Path $RepoRoot '.venv\Scripts\python.exe' }
if (-not $Today) { $Today = Get-Date -Format 'yyyy-MM-dd' }
$LogDir     = Join-Path $RepoRoot 'logs'
$LogFile    = Join-Path $LogDir 'daily_update.log'
$Branch     = 'main'
$BranchRef  = "refs/heads/$Branch"
$DataPaths  = @('site/data', 'state')
$CodePaths  = @('scraper', 'config')
$ScrapeTimeoutMinutes = 40
$MaxLogLines = 2000
$CommitMsg  = "data: $Today"

# Used by the scraper: User-Agent repo link (scraper/http.py) and the site
# link in feed.xml (scraper/export.py).
$env:SEMI_JOBS_REPO_URL = 'https://github.com/NguyenDangDrexel/semi-jobs'
$env:SEMI_JOBS_SITE_URL = 'https://nguyendangdrexel.github.io/semi-jobs/'
$env:PYTHONUTF8 = '1'
$env:PYTHONIOENCODING = 'utf-8'
$env:GIT_TERMINAL_PROMPT = '0'   # never wait for a password prompt in a hidden window

New-Item -ItemType Directory -Force -Path $LogDir | Out-Null

function Write-Log([string]$Message) {
    $line = '{0}  {1}' -f (Get-Date -Format 'yyyy-MM-dd HH:mm:ss'), $Message
    Add-Content -Path $LogFile -Value $line -Encoding UTF8
    Write-Host $line
}

function Limit-Log {
    try {
        $lines = @(Get-Content -Path $LogFile -Encoding UTF8 -ErrorAction Stop)
        if ($lines.Count -gt $MaxLogLines) {
            $keep = $lines[($lines.Count - $MaxLogLines)..($lines.Count - 1)]
            Set-Content -Path $LogFile -Value $keep -Encoding UTF8
        }
    } catch { }
}

# Run git with the given argument array; log its output; return the exit code.
# Arguments are passed as one array (Invoke-Git @('pull', '--rebase')) because
# PowerShell would read bare -q / --rebase / -- as its own parameter syntax.
function Invoke-Git([string[]]$GitArgs) {
    $out = & git @GitArgs 2>&1
    $code = $LASTEXITCODE
    foreach ($o in $out) {
        # PS 5.1 wraps stderr lines in ErrorRecords; take the plain message,
        # keep the last part of progress lines (\r) and drop terminal escapes.
        if ($o -is [System.Management.Automation.ErrorRecord]) { $s = $o.Exception.Message } else { $s = "$o" }
        if ($s -eq 'System.Management.Automation.RemoteException') { continue }
        $s = ($s -split "`r")[-1]
        $s = ($s -replace "\x1B\[[0-9;]*[A-Za-z]", '' -replace '\[K', '').TrimEnd()
        if ($s) { Write-Log "    git: $s" }
    }
    return $code
}

# Run git and return its non-empty stdout lines as an array (also for one
# line, so [0] is the first line, not its first character); $null on error.
function Get-GitOutput([string[]]$GitArgs) {
    $out = & git @GitArgs 2>$null
    if ($LASTEXITCODE -ne 0) { return $null }
    $lines = @($out | ForEach-Object { "$_".Trim() } | Where-Object { $_ })
    return ,$lines
}

function Test-GitOperationInProgress {
    $gitDir = Get-GitOutput @('rev-parse', '--git-dir')
    if (-not $gitDir) { return $false }
    $gitDir = $gitDir[0]
    if (-not [System.IO.Path]::IsPathRooted($gitDir)) { $gitDir = Join-Path $RepoRoot $gitDir }
    foreach ($name in 'rebase-merge', 'rebase-apply', 'MERGE_HEAD', 'CHERRY_PICK_HEAD') {
        if (Test-Path (Join-Path $gitDir $name)) { return $true }
    }
    return $false
}

# $true when HEAD is local main and no rebase/merge/cherry-pick is in progress.
function Test-OnMain {
    $current = Get-GitOutput @('symbolic-ref', '-q', 'HEAD')
    if (-not $current -or $current[0] -ne $BranchRef) {
        Write-Log "ERROR: the repo is not on branch '$Branch' (HEAD: '$current')."
        return $false
    }
    if (Test-GitOperationInProgress) {
        Write-Log 'ERROR: a rebase/merge/cherry-pick is in progress in the repo.'
        return $false
    }
    return $true
}

# Subjects of local main's commits that the remote does not have; $null on error.
function Get-UnpushedSubjects {
    return Get-GitOutput @('log', '--format=%s', "$Remote/$Branch..$BranchRef")
}

# $true when every unpushed commit on local main is a "data: " commit that
# touches only site/data/ and state/ (and none is a merge, whose changes
# --name-only would not list).
function Test-OnlyDataUnpushed {
    $range = "$Remote/$Branch..$BranchRef"
    $ahead = Get-UnpushedSubjects
    $merges = Get-GitOutput @('rev-list', '--merges', $range)
    $paths = Get-GitOutput @('log', '--format=', '--name-only', '--no-renames', $range)
    if ($null -eq $ahead -or $null -eq $merges -or $null -eq $paths) {
        Write-Log "ERROR: cannot compare $BranchRef with $Remote/$Branch (no remote-tracking branch?)."
        return $false
    }
    $others = @($ahead | Where-Object { -not $_.StartsWith('data: ') })
    if ($others.Count -gt 0) {
        Write-Log ("ERROR: unpushed non-data commits on $Branch`: " + ($others -join ' | ') +
                   '. This job only publishes data commits; push or reset them yourself.')
        return $false
    }
    if ($merges.Count -gt 0) {
        Write-Log "ERROR: unpushed merge commit(s) on $Branch. This job only publishes data commits; push or reset them yourself."
        return $false
    }
    $outside = @($paths | Sort-Object -Unique |
        Where-Object { -not ($_.StartsWith('site/data/') -or $_.StartsWith('state/')) })
    if ($outside.Count -gt 0) {
        Write-Log ("ERROR: unpushed commits on $Branch change files outside site/data/ and state/: " +
                   ($outside -join ' | ') + '. This job only publishes data; push or reset them yourself.')
        return $false
    }
    return $true
}

# git fetch <remote> main so the data-only check sees the real remote, not a
# stale remote-tracking branch. 3 tries.
function Invoke-Fetch {
    for ($attempt = 1; $attempt -le 3; $attempt++) {
        if ((Invoke-Git @('fetch', '-q', $Remote, $Branch)) -eq 0) { return $true }
        if ($attempt -lt 3) { Start-Sleep -Seconds 30 }
    }
    Write-Log "ERROR: git fetch $Remote $Branch failed 3 times; not pushing."
    return $false
}

function Test-DataCommitToday {
    $subjects = Get-GitOutput @('log', '-n', '30', '--format=%s', 'HEAD')
    if (-not $subjects) { return $false }
    foreach ($s in $subjects) {
        if ($s.StartsWith($CommitMsg)) { return $true }
    }
    return $false
}

# Put site/data and state back to HEAD (index and files) and delete untracked files there.
function Restore-Data {
    & git reset -q -- @DataPaths 2>$null | Out-Null
    foreach ($p in $DataPaths) {
        & git checkout HEAD -- $p 2>$null | Out-Null
        if ($LASTEXITCODE -ne 0) { Write-Log "    nothing committed in $p yet" }
    }
    & git clean -fdq -- @DataPaths 2>$null | Out-Null
}

# git pull --rebase --autostash; retries network errors, aborts a conflicted rebase.
function Invoke-Pull {
    for ($attempt = 1; $attempt -le 3; $attempt++) {
        Write-Log "git pull --rebase --autostash $Remote $Branch (attempt $attempt)"
        $code = Invoke-Git @('pull', '-q', '--rebase', '--autostash', $Remote, $Branch)
        if ($code -eq 0) { return $true }
        if (Test-GitOperationInProgress) {
            Write-Log 'ERROR: pull --rebase stopped on a conflict; running git rebase --abort.'
            Invoke-Git @('rebase', '--abort') | Out-Null
            return $false
        }
        if ($attempt -lt 3) { Start-Sleep -Seconds 60 }
    }
    Write-Log 'ERROR: git pull failed 3 times (network? credentials?).'
    return $false
}

# Push local main (never whatever HEAD is) after checking that only data
# commits would be published. On rejection: pull --rebase and push once more.
function Invoke-Push {
    $refspec = "${BranchRef}:${BranchRef}"
    if (-not (Invoke-Fetch)) { return $false }
    if (-not (Test-OnlyDataUnpushed)) { return $false }
    Write-Log "git push $Remote $refspec"
    if ((Invoke-Git @('push', '-q', $Remote, $refspec)) -eq 0) { return $true }
    Write-Log 'Push rejected or failed; pulling with rebase and retrying once.'
    if (-not (Test-OnMain)) { return $false }
    if (-not (Invoke-Pull)) { return $false }
    if (-not (Test-OnlyDataUnpushed)) { return $false }
    if ((Invoke-Git @('push', '-q', $Remote, $refspec)) -eq 0) { return $true }
    Write-Log 'ERROR: push failed twice. The data commit stays local; the next run pushes it.'
    return $false
}

function Invoke-Main {
    Set-Location -LiteralPath $RepoRoot
    Write-Log "=== semi-jobs daily update, repo $RepoRoot"

    if (-not (Get-Command git -ErrorAction SilentlyContinue)) {
        Write-Log 'ERROR: git is not on PATH.'
        return 1
    }
    if (-not (Test-Path -LiteralPath $Python)) {
        Write-Log "ERROR: $Python not found. Create the venv (see README, Running locally)."
        return 1
    }

    # 0. Refuse anything that could publish something other than fresh data.
    if (-not (Test-OnMain)) { Write-Log 'Nothing done.'; return 1 }
    if (-not (Test-OnlyDataUnpushed)) { Write-Log 'Nothing done.'; return 1 }

    # 1. Already done today? (checked before the network, then again after pulling)
    if (-not $Force -and (Test-DataCommitToday)) {
        $ahead = Get-UnpushedSubjects
        if ($ahead -and $ahead.Count -gt 0) {
            Write-Log "'$CommitMsg' exists; pushing $($ahead.Count) data commit(s) not pushed yet."
            if (Invoke-Push) { return 0 } else { return 1 }
        }
        Write-Log "Already updated today ('$CommitMsg' is in the history). Skipping."
        return 0
    }

    $dirtyCode = Get-GitOutput (@('status', '--porcelain', '--') + $CodePaths)
    if ($null -eq $dirtyCode -or $dirtyCode.Count -gt 0) {
        Write-Log ("ERROR: uncommitted changes in scraper/ or config/: " + ($dirtyCode -join ' | ') +
                   '. Commit or discard them first; half-edited code must not publish data. Nothing done.')
        return 1
    }

    # 2. Leftovers from a killed or manual run would only get in the way.
    $dirty = Get-GitOutput (@('status', '--porcelain', '--') + $DataPaths)
    if ($dirty) {
        Write-Log "Discarding $(@($dirty).Count) uncommitted change(s) in site/data and state from an earlier run."
        Restore-Data
    }

    # 3. Pull.
    if (-not (Invoke-Pull)) { return 1 }
    if (-not $Force -and (Test-DataCommitToday)) {
        Write-Log "Already updated today after pulling ('$CommitMsg'). Skipping."
        return 0
    }

    # 4. Scrape.
    Write-Log "Running $Python -m scraper (time limit $ScrapeTimeoutMinutes min)"
    $outFile = Join-Path $LogDir 'scrape_stdout.tmp'
    $errFile = Join-Path $LogDir 'scrape_stderr.tmp'
    $proc = Start-Process -FilePath $Python -ArgumentList '-m', 'scraper' `
        -WorkingDirectory $RepoRoot -NoNewWindow -PassThru `
        -RedirectStandardOutput $outFile -RedirectStandardError $errFile
    $null = $proc.Handle   # keeps ExitCode readable after exit (PS 5.1 quirk)
    $finished = $proc.WaitForExit($ScrapeTimeoutMinutes * 60 * 1000)
    if (-not $finished) {
        try { $proc.Kill() } catch { }
        $proc.WaitForExit(30000) | Out-Null
        $exit = 'timeout'
    } else {
        $proc.WaitForExit()   # flush redirected output
        $exit = $proc.ExitCode
    }
    # Scraper log (stderr) then its JSON summary (stdout), indented, in one write.
    foreach ($f in $errFile, $outFile) {
        if (Test-Path $f) {
            $lines = @(Get-Content -Path $f -Encoding UTF8 |
                ForEach-Object { "$_".TrimEnd() } | Where-Object { $_ } |
                ForEach-Object { "    $_" })
            if ($lines.Count -gt 0) { Add-Content -Path $LogFile -Value $lines -Encoding UTF8 }
            Remove-Item -Force $f -ErrorAction SilentlyContinue
        }
    }
    if ($exit -ne 0) {
        Write-Log "ERROR: scraper failed (exit $exit). Restoring site/data and state from git; nothing committed."
        Restore-Data
        return 1
    }
    Write-Log 'Scraper finished OK.'

    # 5. The scrape took a while: make sure we are still on main before committing.
    if (-not (Test-OnMain)) {
        Write-Log 'Restoring site/data and state; nothing committed or pushed.'
        Restore-Data
        return 1
    }
    $changed = Get-GitOutput (@('status', '--porcelain', '--') + $DataPaths)
    if (-not $changed) {
        Write-Log 'No changes in site/data or state; nothing to commit.'
        return 0
    }
    if ((Invoke-Git (@('add', '-A', '--') + $DataPaths)) -ne 0) {
        Write-Log 'ERROR: git add failed.'
        Restore-Data
        return 1
    }
    # "-- paths" commits only site/data and state, even if other files are staged.
    if ((Invoke-Git (@('commit', '-q', '-m', $CommitMsg, '--') + $DataPaths)) -ne 0) {
        Write-Log 'ERROR: git commit failed (is user.name / user.email set?).'
        Restore-Data
        return 1
    }
    Write-Log "Committed '$CommitMsg'."
    if (Invoke-Push) {
        Write-Log 'Pushed. GitHub Actions will test and deploy the site.'
        return 0
    }
    return 1
}

# One run per repo at a time (a manual run while the scheduled one is busy just exits).
$sha = [System.Security.Cryptography.SHA1]::Create()
$repoHash = [System.BitConverter]::ToString(
    $sha.ComputeHash([System.Text.Encoding]::UTF8.GetBytes($RepoRoot.ToLowerInvariant()))).Replace('-', '')
$mutex = New-Object System.Threading.Mutex($false, "semi-jobs-daily-update-$repoHash")
$haveLock = $false
try {
    try { $haveLock = $mutex.WaitOne(0) } catch [System.Threading.AbandonedMutexException] { $haveLock = $true }
    if (-not $haveLock) {
        Write-Log 'Another daily update is already running. Exiting.'
        $code = 0
    } else {
        $code = Invoke-Main
    }
} catch {
    Write-Log "ERROR: unexpected failure: $($_.Exception.Message)"
    $code = 1
} finally {
    if ($haveLock) { $mutex.ReleaseMutex() }
    $mutex.Dispose()
    Write-Log "=== done, exit $code"
    Limit-Log
}
exit $code
