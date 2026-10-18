[CmdletBinding()]
param(
    [Parameter(Mandatory = $true)]
    [string]$InstallDir
)

$ErrorActionPreference = "Stop"
$profileName = "BackendOS Console"
$profileGuid = "{183d0b41-d5eb-4225-a360-967ad5e56f68}"
$assetName = "07_backendos_terminal_states.gif"

try {
    $installInput = $InstallDir.Trim().Trim('"')
    $installRoot = (Resolve-Path -LiteralPath $installInput).Path
    $assetPath = Join-Path $installRoot (Join-Path "assets\backendos_terminal_animation" $assetName)
    if (-not (Test-Path -LiteralPath $assetPath -PathType Leaf)) {
        Write-Warning "BackendOS terminal asset was not found: $assetPath"
        exit 2
    }

    function Remove-JsonComments {
        param([string]$Text)

        $builder = New-Object System.Text.StringBuilder
        $inString = $false
        $escaped = $false
        $lineComment = $false
        $blockComment = $false

        for ($index = 0; $index -lt $Text.Length; $index++) {
            $current = $Text[$index]
            $next = if ($index + 1 -lt $Text.Length) { $Text[$index + 1] } else { [char]0 }

            if ($lineComment) {
                if ($current -eq "`r" -or $current -eq "`n") {
                    [void]$builder.Append($current)
                    $lineComment = $false
                }
                continue
            }

            if ($blockComment) {
                if ($current -eq "*" -and $next -eq "/") {
                    $blockComment = $false
                    $index++
                } elseif ($current -eq "`r" -or $current -eq "`n") {
                    [void]$builder.Append($current)
                }
                continue
            }

            if ($inString) {
                [void]$builder.Append($current)
                if ($escaped) {
                    $escaped = $false
                } elseif ($current -eq "\") {
                    $escaped = $true
                } elseif ($current -eq '"') {
                    $inString = $false
                }
                continue
            }

            if ($current -eq '"') {
                $inString = $true
                [void]$builder.Append($current)
            } elseif ($current -eq "/" -and $next -eq "/") {
                $lineComment = $true
                $index++
            } elseif ($current -eq "/" -and $next -eq "*") {
                $blockComment = $true
                $index++
            } else {
                [void]$builder.Append($current)
            }
        }

        return $builder.ToString()
    }

    function Remove-JsonTrailingCommas {
        param([string]$Text)

        $builder = New-Object System.Text.StringBuilder
        $inString = $false
        $escaped = $false

        for ($index = 0; $index -lt $Text.Length; $index++) {
            $current = $Text[$index]
            if ($inString) {
                [void]$builder.Append($current)
                if ($escaped) {
                    $escaped = $false
                } elseif ($current -eq "\") {
                    $escaped = $true
                } elseif ($current -eq '"') {
                    $inString = $false
                }
                continue
            }

            if ($current -eq '"') {
                $inString = $true
                [void]$builder.Append($current)
                continue
            }

            if ($current -eq ",") {
                $lookahead = $index + 1
                while ($lookahead -lt $Text.Length -and [char]::IsWhiteSpace($Text[$lookahead])) {
                    $lookahead++
                }
                if ($lookahead -lt $Text.Length -and ($Text[$lookahead] -eq "}" -or $Text[$lookahead] -eq "]")) {
                    continue
                }
            }

            [void]$builder.Append($current)
        }

        return $builder.ToString()
    }

    function Add-Or-SetProperty {
        param(
            [Parameter(Mandatory = $true)][object]$Object,
            [Parameter(Mandatory = $true)][string]$Name,
            [Parameter(Mandatory = $true)][object]$Value
        )

        if ($null -ne $Object.PSObject.Properties[$Name]) {
            $Object.$Name = $Value
        } else {
            Add-Member -InputObject $Object -MemberType NoteProperty -Name $Name -Value $Value
        }
    }

    function Find-TerminalSettingsPath {
        $existingCandidates = @(
            (Join-Path $env:LOCALAPPDATA "Packages\Microsoft.WindowsTerminal_8wekyb3d8bbwe\LocalState\settings.json"),
            (Join-Path $env:LOCALAPPDATA "Packages\Microsoft.WindowsTerminalPreview_8wekyb3d8bbwe\LocalState\settings.json"),
            (Join-Path $env:LOCALAPPDATA "Microsoft\Windows Terminal\settings.json")
        )
        foreach ($candidate in $existingCandidates) {
            if (Test-Path -LiteralPath $candidate -PathType Leaf) {
                return $candidate
            }
        }

        $wtCandidates = @(
            (Join-Path $env:LOCALAPPDATA "Microsoft\WindowsApps\wt.exe"),
            (Join-Path $env:LOCALAPPDATA "Microsoft\WindowsApps\Microsoft.WindowsTerminal_8wekyb3d8bbwe\wt.exe")
        )
        $wtAvailable = $false
        foreach ($candidate in $wtCandidates) {
            if (Test-Path -LiteralPath $candidate -PathType Leaf) {
                $wtAvailable = $true
                break
            }
        }
        if (-not $wtAvailable) {
            return $null
        }

        $newSettingsPath = $existingCandidates[0]
        $parent = Split-Path -Parent $newSettingsPath
        New-Item -ItemType Directory -Force -Path $parent | Out-Null
        return $newSettingsPath
    }

    $settingsPath = Find-TerminalSettingsPath
    if ([string]::IsNullOrWhiteSpace($settingsPath)) {
        Write-Warning "Windows Terminal was not detected; keeping the normal console fallback."
        exit 3
    }

    if (Test-Path -LiteralPath $settingsPath -PathType Leaf) {
        $rawSettings = Get-Content -LiteralPath $settingsPath -Raw -Encoding UTF8
    } else {
        $rawSettings = '{"$schema":"https://aka.ms/terminal-profiles-schema","profiles":{"defaults":{},"list":[]},"schemes":[],"themes":[]}'
    }
    $jsonSettings = Remove-JsonTrailingCommas (Remove-JsonComments $rawSettings)
    $settings = $jsonSettings | ConvertFrom-Json

    if ($null -eq $settings.PSObject.Properties["profiles"]) {
        Add-Member -InputObject $settings -MemberType NoteProperty -Name "profiles" -Value ([pscustomobject]@{})
    }
    if ($null -eq $settings.profiles.PSObject.Properties["defaults"]) {
        Add-Member -InputObject $settings.profiles -MemberType NoteProperty -Name "defaults" -Value ([pscustomobject]@{})
    }

    $defaults = $settings.profiles.defaults
    $defaultImage = $defaults.PSObject.Properties["backgroundImage"]
    if ($null -ne $defaultImage -and ([IO.Path]::GetFileName([string]$defaultImage.Value) -ieq $assetName)) {
        foreach ($propertyName in @("backgroundImage", "backgroundImageOpacity", "backgroundImageAlignment", "backgroundImageStretchMode")) {
            if ($null -ne $defaults.PSObject.Properties[$propertyName]) {
                $defaults.PSObject.Properties.Remove($propertyName)
            }
        }
    }

    $profileList = @()
    if ($null -ne $settings.profiles.PSObject.Properties["list"] -and $null -ne $settings.profiles.list) {
        $profileList = @($settings.profiles.list)
    }
    $profile = $profileList | Where-Object {
        ([string]$_.name -eq $profileName) -or ([string]$_.guid -eq $profileGuid)
    } | Select-Object -First 1
    if ($null -eq $profile) {
        $profile = [pscustomobject]@{}
        $profileList += $profile
    }

    Add-Or-SetProperty $profile "backgroundImage" $assetPath
    Add-Or-SetProperty $profile "backgroundImageOpacity" 0.55
    Add-Or-SetProperty $profile "backgroundImageAlignment" "bottomRight"
    Add-Or-SetProperty $profile "backgroundImageStretchMode" "uniform"
    Add-Or-SetProperty $profile "commandline" "%SystemRoot%\System32\cmd.exe"
    Add-Or-SetProperty $profile "guid" $profileGuid
    Add-Or-SetProperty $profile "hidden" $false
    Add-Or-SetProperty $profile "name" $profileName
    Add-Or-SetProperty $profile "startingDirectory" $installRoot
    Add-Or-SetProperty $settings.profiles "list" $profileList

    if (Test-Path -LiteralPath $settingsPath -PathType Leaf) {
        Copy-Item -LiteralPath $settingsPath -Destination "$settingsPath.backendos.bak" -Force
    }
    $temporaryPath = "$settingsPath.$PID.tmp"
    $settings | ConvertTo-Json -Depth 100 | Set-Content -LiteralPath $temporaryPath -Encoding UTF8
    Move-Item -LiteralPath $temporaryPath -Destination $settingsPath -Force

    $stampDirectory = Join-Path $env:LOCALAPPDATA "BackendOS"
    New-Item -ItemType Directory -Force -Path $stampDirectory | Out-Null
    $stampPath = Join-Path $stampDirectory "terminal-profile-v1.stamp"
    $installRootWithSlash = $installRoot.TrimEnd("\") + "\"
    @(
        "ProfileVersion=1",
        "InstallRoot=$installRootWithSlash",
        "AssetPath=$assetPath"
    ) | Set-Content -LiteralPath $stampPath -Encoding ASCII

    Write-Output "[OK] BackendOS Console profile provisioned: $settingsPath"
    Write-Output "[OK] BackendOS terminal asset: $assetPath"
    Write-Output "[OK] BackendOS Terminal profile stamp: $stampPath"
    exit 0
} catch {
    Write-Warning ("BackendOS Terminal profile provisioning failed: " + $_.Exception.Message)
    exit 4
}
