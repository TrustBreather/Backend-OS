$ErrorActionPreference = "Stop"

$Root = Split-Path -Parent $MyInvocation.MyCommand.Path
$Port = "3210"
$Token = ""
$EnvPath = Join-Path $Root ".env"

if (Test-Path -LiteralPath $EnvPath -PathType Leaf) {
    foreach ($line in Get-Content -LiteralPath $EnvPath) {
        if ($line -match '^\s*PORT\s*=\s*(.*?)\s*$') {
            $Port = $Matches[1].Trim().Trim('"', "'")
        }
        if ($line -match '^\s*GPT_AGENT_TOKEN\s*=\s*(.*?)\s*$') {
            $Token = $Matches[1].Trim().Trim('"', "'")
        }
    }
}

if ([string]::IsNullOrWhiteSpace($Token)) {
    Write-Error "GPT_AGENT_TOKEN is missing from $EnvPath"
    exit 1
}

$headers = @{ Authorization = "Bearer $Token" }
$endpoint = "http://127.0.0.1:$Port/v1/update/apply"
try {
    $response = Invoke-RestMethod -Uri $endpoint -Method Post -Headers $headers -TimeoutSec 15
    $response | ConvertTo-Json -Depth 6
    if ($response.status -eq "UPDATE_SCHEDULED") {
        Write-Host "BackendOS update scheduled. The current process will restart after the verified swap."
    }
    exit 0
} catch {
    $detail = $_.Exception.Message
    if ($_.ErrorDetails -and $_.ErrorDetails.Message) {
        $detail = $_.ErrorDetails.Message
    }
    Write-Error "BackendOS update request failed: $detail"
    exit 1
}
