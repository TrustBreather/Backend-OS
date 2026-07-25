@echo off
setlocal

set "DEFAULT_EXE=dist_armored\gpt_agent.exe"
set "INPUT_EXE=%~1"
if "%INPUT_EXE%"=="" set "INPUT_EXE=%DEFAULT_EXE%"

set "CHUNK_MIB=%~2"
if "%CHUNK_MIB%"=="" set "CHUNK_MIB=23"

powershell -NoProfile -ExecutionPolicy Bypass -Command ^
  "$ErrorActionPreference = 'Stop';" ^
  "$inputPath = [System.IO.Path]::GetFullPath('%INPUT_EXE%');" ^
  "if (-not (Test-Path -LiteralPath $inputPath -PathType Leaf)) { throw \"Input exe not found: $inputPath\" }" ^
  "$chunkMiB = [int]('%CHUNK_MIB%');" ^
  "if ($chunkMiB -lt 1 -or $chunkMiB -ge 25) { throw 'Chunk size must be between 1 and 24 MiB.' }" ^
  "$chunkSize = $chunkMiB * 1024 * 1024;" ^
  "$stamp = Get-Date -Format 'yyyyMMdd_HHmmss';" ^
  "$baseName = [System.IO.Path]::GetFileName($inputPath);" ^
  "$parent = [System.IO.Path]::GetDirectoryName($inputPath);" ^
  "$outDir = Join-Path $parent ($baseName + '.parts\' + $stamp);" ^
  "[void](New-Item -ItemType Directory -Path $outDir -Force);" ^
  "$hash = (Get-FileHash -LiteralPath $inputPath -Algorithm SHA256).Hash;" ^
  "$buffer = New-Object byte[] $chunkSize;" ^
  "$stream = [System.IO.File]::OpenRead($inputPath);" ^
  "$chunks = @();" ^
  "try { $index = 0; while (($read = $stream.Read($buffer, 0, $buffer.Length)) -gt 0) { $index++; $chunkName = ('{0}.part{1:D3}' -f $baseName, $index); $chunkPath = Join-Path $outDir $chunkName; $out = [System.IO.File]::Create($chunkPath); try { $out.Write($buffer, 0, $read) } finally { $out.Dispose() }; $chunks += [pscustomobject]@{ file = $chunkName; bytes = $read; sha256 = (Get-FileHash -LiteralPath $chunkPath -Algorithm SHA256).Hash } } } finally { $stream.Dispose() }" ^
  "$manifest = [pscustomobject]@{ original_file = $baseName; original_bytes = (Get-Item -LiteralPath $inputPath).Length; original_sha256 = $hash; chunk_size_mib = $chunkMiB; chunk_count = $chunks.Count; chunks = $chunks };" ^
  "$manifestJson = ConvertTo-Json -InputObject $manifest -Depth 5;" ^
  "Set-Content -LiteralPath (Join-Path $outDir 'manifest.json') -Encoding UTF8 -Value $manifestJson;" ^
  "$joinPs1 = Join-Path $outDir 'join_gpt_agent.ps1';" ^
  "$joinBat = Join-Path $outDir 'join_gpt_agent.bat';" ^
  "$ps1Lines = @('$ErrorActionPreference = \"Stop\"','$manifestJson = Get-Content -LiteralPath \"manifest.json\" -Raw','$manifest = ConvertFrom-Json -InputObject $manifestJson','$outFile = $manifest.original_file','if (Test-Path -LiteralPath $outFile) { throw \"Output already exists: $outFile\" }','$dest = [System.IO.File]::Create($outFile)','try { foreach ($chunk in $manifest.chunks) { $src = [System.IO.File]::OpenRead($chunk.file); try { $src.CopyTo($dest) } finally { $src.Dispose() } } } finally { $dest.Dispose() }','$actual = (Get-FileHash -LiteralPath $outFile -Algorithm SHA256).Hash','if ($actual -ne $manifest.original_sha256) { throw \"SHA256 mismatch after join\" }','Write-Host \"Rebuilt $outFile OK: $actual\"');" ^
  "Set-Content -LiteralPath $joinPs1 -Encoding UTF8 -Value $ps1Lines;" ^
  "$joinLines = @('@echo off','setlocal','powershell -NoProfile -ExecutionPolicy Bypass -File \"%%~dp0join_gpt_agent.ps1\"','if errorlevel 1 exit /b 1');" ^
  "Set-Content -LiteralPath $joinBat -Encoding ASCII -Value $joinLines;" ^
  "Write-Host ('Split complete: ' + $outDir);" ^
  "Write-Host ('Chunks: ' + $chunks.Count + ' x <= ' + $chunkMiB + ' MiB');" ^
  "Write-Host ('Original SHA256: ' + $hash);"

if errorlevel 1 exit /b 1
endlocal
