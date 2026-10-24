param(
    [Parameter(Mandatory = $true)]
    [string]$StatePath
)

$ErrorActionPreference = "Stop"
$script:BackupCreated = $false
$script:SwapCompleted = $false

function Write-Result {
    param(
        [string]$ResultPath,
        [string]$Status,
        [string]$Summary,
        [int]$ExitCode
    )

    try {
        $result = [ordered]@{
            schema_version = 1
            status = $Status
            summary = $Summary
            completed_at_utc = [DateTime]::UtcNow.ToString("o")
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

function Fail-Update {
    param([string]$Message)
    Write-Result -ResultPath $script:ResultPath -Status "FAILED" -Summary $Message -ExitCode 1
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

    $parentPid = [Int32]$state.parent_pid
    $deadline = [DateTime]::UtcNow.AddSeconds(45)
    while ($true) {
        try {
            Get-Process -Id $parentPid -ErrorAction Stop | Out-Null
            if ([DateTime]::UtcNow -ge $deadline) {
                throw "The running BackendOS process did not exit before the update timeout."
            }
            Start-Sleep -Milliseconds 250
        } catch [Microsoft.PowerShell.Commands.ProcessCommandException] {
            break
        }
    }

    if (-not (Test-Path -LiteralPath $candidate -PathType Leaf)) {
        throw "The staged candidate executable is missing."
    }
    $candidateInfo = Get-Item -LiteralPath $candidate
    if ($candidateInfo.Length -ne $expectedBytes) {
        throw "The staged candidate byte count does not match the manifest."
    }
    $candidateHash = (Get-FileHash -LiteralPath $candidate -Algorithm SHA256).Hash.ToUpperInvariant()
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

    $newProcess = Start-Process -FilePath $target -WorkingDirectory ([IO.Path]::GetDirectoryName($target)) -PassThru
    $healthDeadline = [DateTime]::UtcNow.AddSeconds($healthTimeout)
    $healthy = $false
    while ([DateTime]::UtcNow -lt $healthDeadline) {
        Start-Sleep -Milliseconds 500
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
            # The new process may still be starting; continue until timeout.
        }
    }

    if (-not $healthy) {
        try {
            if ($newProcess -and -not $newProcess.HasExited) {
                Stop-Process -Id $newProcess.Id -Force -ErrorAction SilentlyContinue
            }
        } catch {
        }
        $failedCandidate = "$target.failed.$PID"
        if (Test-Path -LiteralPath $target -PathType Leaf) {
            Move-Item -LiteralPath $target -Destination $failedCandidate -Force
        }
        if (Test-Path -LiteralPath $backup -PathType Leaf) {
            Move-Item -LiteralPath $backup -Destination $target
        }
        $restored = Start-Process -FilePath $target -WorkingDirectory ([IO.Path]::GetDirectoryName($target)) -PassThru
        Write-Result -ResultPath $script:ResultPath -Status "ROLLED_BACK" -Summary "New BackendOS failed its health check; the previous executable was restored." -ExitCode 1
    }

    Write-Result -ResultPath $script:ResultPath -Status "UPDATED" -Summary "BackendOS executable replaced and health check passed." -ExitCode 0
} catch {
    try {
        if ($script:SwapCompleted -and (Test-Path -LiteralPath $target -PathType Leaf) -and (Test-Path -LiteralPath $backup -PathType Leaf)) {
            $failedCandidate = "$target.failed.$PID"
            Move-Item -LiteralPath $target -Destination $failedCandidate -Force
            Move-Item -LiteralPath $backup -Destination $target
        } elseif ($script:BackupCreated -and (-not (Test-Path -LiteralPath $target)) -and (Test-Path -LiteralPath $backup -PathType Leaf)) {
            Move-Item -LiteralPath $backup -Destination $target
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
