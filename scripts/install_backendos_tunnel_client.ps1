param(
    [Parameter(Mandatory = $true)]
    [string]$SourcePath
)

$workspaceRoot = Split-Path -Parent $PSScriptRoot
$source = [System.IO.Path]::GetFullPath($SourcePath)
$target = Join-Path $workspaceRoot "runtime\tunnel-client\tunnel-client.exe"

if (-not (Test-Path -LiteralPath $source -PathType Leaf)) {
    throw "Tunnel-client source binary does not exist: $source"
}

$sourceItem = Get-Item -LiteralPath $source
if ($sourceItem.Extension -ine ".exe") {
    throw "Tunnel-client source must be a Windows executable: $source"
}

$targetParent = Split-Path -Parent $target
New-Item -ItemType Directory -Path $targetParent -Force | Out-Null
Copy-Item -LiteralPath $source -Destination $target -Force

$sourceHash = (Get-FileHash -Algorithm SHA256 -LiteralPath $source).Hash
$targetHash = (Get-FileHash -Algorithm SHA256 -LiteralPath $target).Hash
if ($sourceHash -ne $targetHash) {
    throw "Tunnel-client copy hash mismatch: source=$sourceHash target=$targetHash"
}

[pscustomobject]@{
    target = $target
    bytes = (Get-Item -LiteralPath $target).Length
    sha256 = $targetHash
    managed_by = "BackendOS"
}
