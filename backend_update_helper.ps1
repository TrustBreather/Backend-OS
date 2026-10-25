param(
    [Parameter(Mandatory = $true)]
    [string]$StatePath
)

$ErrorActionPreference = "Stop"
$script:BackupCreated = $false
$script:SwapCompleted = $false

function Start-BackendProcess {
    param(
        [Parameter(Mandatory = $true)]
        [string]$Executable,
        [Parameter(Mandatory = $true)]
        [string]$WorkingDirectory,
        [Parameter(Mandatory = $true)]
        [string]$RuntimeTempDirectory,
        [string]$StdoutPath = "",
        [string]$StderrPath = "",
        [bool]$RefreshManagedAssets = $false
    )

    # A one-file PyInstaller EXE extracts python312.dll into TEMP before the
    # launcher can write any application log.  Do not inherit an arbitrary,
    # shared TEMP directory (for example D:\Temp): each update has one private
    # writable extraction root under .backendos-update instead.
    New-Item -ItemType Directory -Path $RuntimeTempDirectory -Force | Out-Null
    $startInfo = New-Object System.Diagnostics.ProcessStartInfo
    $startInfo.FileName = $Executable
    $startInfo.WorkingDirectory = $WorkingDirectory
    $startInfo.UseShellExecute = $false
    $startInfo.CreateNoWindow = $true
    $startInfo.EnvironmentVariables["TEMP"] = $RuntimeTempDirectory
    $startInfo.EnvironmentVariables["TMP"] = $RuntimeTempDirectory
    if ($RefreshManagedAssets) {
        $startInfo.EnvironmentVariables["BACKENDOS_REFRESH_MANAGED_ASSETS"] = "1"
    } else {
        $startInfo.EnvironmentVariables.Remove("BACKENDOS_REFRESH_MANAGED_ASSETS")
    }

    $redirectOutput = [bool]($StdoutPath -and $StderrPath)
    if ($redirectOutput) {
        $startInfo.RedirectStandardOutput = $true
        $startInfo.RedirectStandardError = $true
    }

    $process = New-Object System.Diagnostics.Process
    $process.StartInfo = $startInfo
    if ($redirectOutput) {
        # ProcessStartInfo has an explicit environment block, unlike the
        # Windows PowerShell Start-Process wrapper. Drain both streams while
        # the candidate runs so its diagnostics remain available without
        # allowing a full pipe to block startup.
        $script:ActiveStdoutPath = $StdoutPath
        $script:ActiveStderrPath = $StderrPath
        $stdoutHandler = [System.Diagnostics.DataReceivedEventHandler]{
            param($sender, $eventArgs)
            if ($null -ne $eventArgs.Data) {
                try { [IO.File]::AppendAllText($script:ActiveStdoutPath, $eventArgs.Data + [Environment]::NewLine) } catch { }
            }
        }
        $stderrHandler = [System.Diagnostics.DataReceivedEventHandler]{
            param($sender, $eventArgs)
            if ($null -ne $eventArgs.Data) {
                try { [IO.File]::AppendAllText($script:ActiveStderrPath, $eventArgs.Data + [Environment]::NewLine) } catch { }
            }
        }
        $process.add_OutputDataReceived($stdoutHandler)
        $process.add_ErrorDataReceived($stderrHandler)
    }

    if (-not $process.Start()) {
        throw "Could not start BackendOS candidate process."
    }
    if ($redirectOutput) {
        $process.BeginOutputReadLine()
        $process.BeginErrorReadLine()
    }
    return $process
}

function Move-FailedCandidate {
    param(
        [Parameter(Mandatory = $true)]
        [string]$Target,
        [Parameter(Mandatory = $true)]
        [string]$FailurePath
    )

    if (Test-Path -LiteralPath $Target -PathType Leaf) {
        Move-Item -LiteralPath $Target -Destination $FailurePath -Force
        $script:FailedCandidatePath = $FailurePath
    }
}

function Get-Sha256 {
    param(
        [Parameter(Mandatory = $true)]
        [string]$Path
    )

    $getFileHash = Get-Command Get-FileHash -ErrorAction SilentlyContinue
    if ($getFileHash) {
        return (Get-FileHash -LiteralPath $Path -Algorithm SHA256).Hash.ToUpperInvariant()
    }

    # Windows PowerShell installations used by clients can be stripped down.
    # Keep manifest verification available without falling back to an external
    # command or weakening the hash check.
    $stream = [IO.File]::OpenRead($Path)
    $sha256 = [Security.Cryptography.SHA256]::Create()
    try {
        return ([BitConverter]::ToString($sha256.ComputeHash($stream))).Replace("-", "")
    } finally {
        $sha256.Dispose()
        $stream.Dispose()
    }
}

function Write-Result {
    param(
        [string]$ResultPath,
        [string]$Status,
        [string]$Summary,
        [int]$ExitCode,
        [hashtable]$Diagnostics = @{}
    )

    try {
        $result = [ordered]@{
            schema_version = 1
            status = $Status
            summary = $Summary
            completed_at_utc = [DateTime]::UtcNow.ToString("o")
            diagnostics = $Diagnostics
        }
        $temporary = "$ResultPath.$PID.tmp"
        ($result | ConvertTo-Json -Depth 5) | Set-Content -LiteralPath $temporary -Encoding UTF8
        Move-Item -LiteralPath $temporary -Destination $ResultPath -Force
    } catch {
        # The process exit code remains authoritative if the diagnostic result
        # cannot be written.
    }
    exit $ExitCode
}

function Build-Diagnostics {
    return [ordered]@{
        parent_pid = $script:ParentPid
        parent_termination = $script:ParentTermination
        candidate_pid = $script:CandidatePid
        health_url = $script:HealthUrl
        health_attempts = $script:HealthAttempts
        last_health_error = $script:LastHealthError
        candidate_stdout_path = $script:CandidateStdoutPath
        candidate_stderr_path = $script:CandidateStderrPath
        failed_candidate_path = $script:FailedCandidatePath
        runtime_temp_dir = $script:CandidateRuntimeTempDirectory
        backup_path = $script:BackupPath
        backup_disposition = $script:BackupDisposition
    }
}

function Fail-Update {
    param([string]$Message)
    Write-Result -ResultPath $script:ResultPath -Status "FAILED" -Summary $Message -ExitCode 1 -Diagnostics (Build-Diagnostics)
}

try {
    if (-not (Test-Path -LiteralPath $StatePath -PathType Leaf)) {
        throw "Update state file does not exist."
    }

    $state = Get-Content -LiteralPath $StatePath -Raw -Encoding UTF8 | ConvertFrom-Json
    $script:ResultPath = [IO.Path]::GetFullPath([string]$state.result_path)
    $target = [IO.Path]::GetFullPath([string]$state.target_path)
    $candidate = [IO.Path]::GetFullPath([string]$state.candidate_path)
    $backup = [IO.Path]::GetFullPath([string]$state.backup_path)
    $expectedSha = ([string]$state.expected_sha256).ToUpperInvariant()
    $expectedBytes = [Int64]$state.expected_bytes
    $healthUrl = [string]$state.health_url
    $healthTimeout = [Int32]$state.health_timeout_sec
    $parentGrace = [Int32]$state.parent_exit_grace_sec
    $parentForceTimeout = [Int32]$state.parent_force_kill_timeout_sec
    $script:CandidateStdoutPath = [IO.Path]::GetFullPath([string]$state.candidate_stdout_path)
    $script:CandidateStderrPath = [IO.Path]::GetFullPath([string]$state.candidate_stderr_path)
    $script:StagingDirectory = [IO.Path]::GetDirectoryName([IO.Path]::GetFullPath($StatePath))
    $script:CandidateRuntimeTempDirectory = Join-Path $script:StagingDirectory "pyi-runtime"
    $script:RollbackRuntimeTempDirectory = Join-Path $script:StagingDirectory "rollback-pyi-runtime"
    $script:BackupPath = $backup
    $script:BackupDisposition = "not_created"
    $refreshManagedAssets = $state.refresh_managed_assets -ne $false
    $script:ParentPid = [Int32]$state.parent_pid
    $script:HealthUrl = $healthUrl
    $script:ParentTermination = "not_observed"
    $script:CandidatePid = $null
    $script:HealthAttempts = 0
    $script:LastHealthError = ""
    $script:FailedCandidatePath = ""

    if ([IO.Path]::GetFileName($target) -ne "gpt_agent.exe") {
        throw "Update target is not gpt_agent.exe."
    }
    if ($expectedSha -notmatch '^[0-9A-F]{64}$' -or $expectedBytes -le 0) {
        throw "Update state contains an invalid expected artifact identity."
    }
    $parsedHealth = [Uri]$healthUrl
    if ($parsedHealth.Scheme -ne "http" -or $parsedHealth.Host -notin @("127.0.0.1", "localhost", "::1")) {
        throw "Update health URL must target localhost."
    }
    if ($parentGrace -lt 1 -or $parentGrace -gt 10 -or $parentForceTimeout -lt 2 -or $parentForceTimeout -gt 30) {
        throw "Update state contains invalid parent termination timeouts."
    }

    $graceDeadline = [DateTime]::UtcNow.AddSeconds($parentGrace)
    $parentStillRunning = $false
    while ([DateTime]::UtcNow -lt $graceDeadline) {
        try {
            Get-Process -Id $script:ParentPid -ErrorAction Stop | Out-Null
            $parentStillRunning = $true
            Start-Sleep -Milliseconds 250
        } catch [Microsoft.PowerShell.Commands.ProcessCommandException] {
            $script:ParentTermination = "graceful"
            $parentStillRunning = $false
            break
        }
    }
    if ($parentStillRunning) {
        try {
            Stop-Process -Id $script:ParentPid -Force -ErrorAction Stop
            $script:ParentTermination = "forced"
        } catch [Microsoft.PowerShell.Commands.ProcessCommandException] {
            $script:ParentTermination = "graceful"
        }
        $forceDeadline = [DateTime]::UtcNow.AddSeconds($parentForceTimeout)
        while ([DateTime]::UtcNow -lt $forceDeadline) {
            try {
                Get-Process -Id $script:ParentPid -ErrorAction Stop | Out-Null
                Start-Sleep -Milliseconds 100
            } catch [Microsoft.PowerShell.Commands.ProcessCommandException] {
                break
            }
        }
        try {
            Get-Process -Id $script:ParentPid -ErrorAction Stop | Out-Null
            throw "The recorded BackendOS PID did not exit after forced termination."
        } catch [Microsoft.PowerShell.Commands.ProcessCommandException] {
            # Expected: the exact old process is gone, so the target EXE is no
            # longer locked and can be replaced.
        }
    }

    if (-not (Test-Path -LiteralPath $candidate -PathType Leaf)) {
        throw "The staged candidate executable is missing."
    }
    $candidateInfo = Get-Item -LiteralPath $candidate
    if ($candidateInfo.Length -ne $expectedBytes) {
        throw "The staged candidate byte count does not match the manifest."
    }
    $candidateHash = Get-Sha256 -Path $candidate
    if ($candidateHash -ne $expectedSha) {
        throw "The staged candidate SHA-256 does not match the manifest."
    }
    if (Test-Path -LiteralPath $backup) {
        throw "The selected backup path already exists; refusing to overwrite it."
    }

    if (Test-Path -LiteralPath $target -PathType Leaf) {
        Move-Item -LiteralPath $target -Destination $backup
        $script:BackupCreated = $true
    }
    try {
        Move-Item -LiteralPath $candidate -Destination $target
        $script:SwapCompleted = $true
    } catch {
        if ((-not (Test-Path -LiteralPath $target)) -and (Test-Path -LiteralPath $backup)) {
            Move-Item -LiteralPath $backup -Destination $target
        }
        throw
    }

    $candidateStart = @{
        Executable = $target
        WorkingDirectory = [IO.Path]::GetDirectoryName($target)
        RuntimeTempDirectory = $script:CandidateRuntimeTempDirectory
        StdoutPath = $script:CandidateStdoutPath
        StderrPath = $script:CandidateStderrPath
        RefreshManagedAssets = $refreshManagedAssets
    }
    $newProcess = Start-BackendProcess @candidateStart
    $script:CandidatePid = $newProcess.Id
    $healthDeadline = [DateTime]::UtcNow.AddSeconds($healthTimeout)
    $healthy = $false
    while ([DateTime]::UtcNow -lt $healthDeadline) {
        Start-Sleep -Milliseconds 500
        $script:HealthAttempts += 1
        try {
            $response = Invoke-WebRequest -Uri $healthUrl -UseBasicParsing -TimeoutSec 3
            if ($response.StatusCode -eq 200) {
                $body = $response.Content | ConvertFrom-Json
                if ([string]$body.status -eq "OK") {
                    $healthy = $true
                    break
                }
            }
        } catch {
            $script:LastHealthError = $_.Exception.Message
            # The new process may still be starting; continue until timeout.
        }
    }

    if (-not $healthy) {
        try {
            if ($newProcess -and -not $newProcess.HasExited) {
                Stop-Process -Id $newProcess.Id -Force -ErrorAction SilentlyContinue
                Wait-Process -Id $newProcess.Id -Timeout 5 -ErrorAction SilentlyContinue
            }
        } catch {
        }
        $failedCandidate = Join-Path $script:StagingDirectory "failed-candidate.exe"
        Move-FailedCandidate -Target $target -FailurePath $failedCandidate
        if (Test-Path -LiteralPath $backup -PathType Leaf) {
            Move-Item -LiteralPath $backup -Destination $target
        }
        $script:BackupDisposition = "restored_after_failed_health_check"
        $rollbackStart = @{
            Executable = $target
            WorkingDirectory = [IO.Path]::GetDirectoryName($target)
            RuntimeTempDirectory = $script:RollbackRuntimeTempDirectory
        }
        $restored = Start-BackendProcess @rollbackStart
        Write-Result -ResultPath $script:ResultPath -Status "ROLLED_BACK" -Summary "New BackendOS failed its health check; the previous executable was restored." -ExitCode 1 -Diagnostics (Build-Diagnostics)
    }

    if (Test-Path -LiteralPath $backup -PathType Leaf) {
        try {
            Remove-Item -LiteralPath $backup -Force
            $script:BackupDisposition = "deleted_after_healthy_update"
        } catch {
            # The live candidate is already healthy. Keep the backup inside the
            # private staging directory for bounded later cleanup instead of
            # turning a successful update into a rollback.
            $script:BackupDisposition = "retained_in_private_staging"
        }
    } else {
        $script:BackupDisposition = "not_needed"
    }
    Write-Result -ResultPath $script:ResultPath -Status "UPDATED" -Summary "BackendOS executable and managed bundle replaced; health check passed." -ExitCode 0 -Diagnostics (Build-Diagnostics)
} catch {
    try {
        if ($script:SwapCompleted -and (Test-Path -LiteralPath $target -PathType Leaf) -and (Test-Path -LiteralPath $backup -PathType Leaf)) {
            $failedCandidate = Join-Path $script:StagingDirectory "failed-candidate.exe"
            Move-FailedCandidate -Target $target -FailurePath $failedCandidate
            Move-Item -LiteralPath $backup -Destination $target
            $script:BackupDisposition = "restored_after_helper_error"
        } elseif ($script:BackupCreated -and (-not (Test-Path -LiteralPath $target)) -and (Test-Path -LiteralPath $backup -PathType Leaf)) {
            Move-Item -LiteralPath $backup -Destination $target
            $script:BackupDisposition = "restored_after_helper_error"
        }
    } catch {
        # Preserve the original failure result; a missing rollback is visible
        # through the helper exit code and result file.
    }
    if (-not $script:ResultPath) {
        $script:ResultPath = "$StatePath.result.json"
    }
    Fail-Update -Message $_.Exception.Message
}
