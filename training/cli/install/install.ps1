<#
.SYNOPSIS
  Nalu CLI + 31 Obliterated Models Universal Windows Installer (Dell, HP, Lenovo, Surface, Custom PC).

.DESCRIPTION
  Installs `nalu` and `nalu-obl` natively on Windows 10/11 (x64 & ARM64):
    1. Detects Python 3.10+ (or installs Python 3.12 via winget automatically).
    2. Installs Nalu CLI + teacher_hub + unified 31-model Obliterated Registry into %USERPROFILE%\.nalu\cli.
    3. Detects NVIDIA CUDA (13.5 / 12.4 + companion cudart DLLs) / Vulkan / CPU / ARM64 and installs
       llama-server.exe automatically via winget or latest ggml-org/llama.cpp GitHub release.
    4. Creates nalu.cmd and nalu-obl.cmd (zero PowerShell ExecutionPolicy friction even under Restricted!)
       plus Git Bash shims in %USERPROFILE%\.nalu\bin and adds it to User PATH.
    5. Optionally downloads a starter model (e.g. -Model micro or -Model portable).

.EXAMPLE
  powershell -NoProfile -ExecutionPolicy Bypass -File training\cli\install\install.ps1
  powershell -NoProfile -ExecutionPolicy Bypass -File training\cli\install\install.ps1 -Model portable
  powershell -NoProfile -ExecutionPolicy Bypass -File training\cli\install\install.ps1 -Update
  powershell -NoProfile -ExecutionPolicy Bypass -File training\cli\install\install.ps1 -Uninstall
  irm https://raw.githubusercontent.com/Michberr2/train/nalu-studio-and-test-studio/training/cli/install/install.ps1 | iex
#>
param(
    [string]$InstallHome = "$env:USERPROFILE\.nalu",
    [string]$BinDir = "",
    [string]$Model = "",
    [string]$RepoUrl = "https://github.com/Michberr2/train.git",
    [string]$Branch = "nalu-studio-and-test-studio",
    [switch]$Update,
    [switch]$Uninstall,
    [switch]$Purge,
    [switch]$SkipLlama,
    [switch]$NoPathEdit,
    [switch]$Standalone,
    [switch]$DryRun
)

$ErrorActionPreference = "Stop"
$ProgressPreference = "SilentlyContinue"

# Windows PowerShell 5.1 defaults to TLS 1.0/1.1; enable TLS 1.2/1.3 for GitHub downloads
try {
    [Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12 -bor [Net.SecurityProtocolType]::Tls13
} catch {
    try { [Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12 } catch {}
}

$Arch = if ($env:PROCESSOR_ARCHITECTURE -match "ARM64" -or $env:PROCESSOR_ARCHITEW6432 -match "ARM64") { "arm64" } else { "x64" }

# Normalize install paths cleanly (safe with spaces like C:\Users\Michael Berry\.nalu)
$InstallHome = [System.IO.Path]::GetFullPath([System.Environment]::ExpandEnvironmentVariables($InstallHome).TrimEnd('\', '/'))
if (-not $BinDir) {
    $BinDir = Join-Path $InstallHome "bin"
} else {
    $BinDir = [System.IO.Path]::GetFullPath([System.Environment]::ExpandEnvironmentVariables($BinDir).TrimEnd('\', '/'))
}

$CliDir = Join-Path $InstallHome "cli"
$LastGoodDir = Join-Path $InstallHome ".cli-last-good"

# Handle -Uninstall cleanly without requiring Python
if ($Uninstall) {
    Write-Host ""
    Write-Host "================================================================" -ForegroundColor Cyan
    Write-Host "  Nalu CLI Uninstaller (Windows / $Arch)" -ForegroundColor Cyan
    Write-Host "================================================================" -ForegroundColor Cyan
    if ($DryRun) {
        Write-Host "[dry-run] Would remove launchers in: $BinDir"
        Write-Host "[dry-run] Would remove CLI files in: $CliDir and $LastGoodDir"
        if ($Purge) {
            Write-Host "[dry-run] Would purge all user data in: $InstallHome"
        } else {
            Write-Host "[dry-run] Would preserve models\, chat_memory.sqlite, stores\, harness.json, swarm.json, cli.json in: $InstallHome"
        }
        exit 0
    }
    foreach ($shim in @("nalu.cmd", "nalu-obl.cmd", "nalu", "nalu-obl", "nalu.ps1", "nalu-obl.ps1")) {
        $p = Join-Path $BinDir $shim
        if (Test-Path -LiteralPath $p) { Remove-Item -Force -LiteralPath $p -ErrorAction SilentlyContinue }
    }
    if (Test-Path -LiteralPath $CliDir) { Remove-Item -Recurse -Force -LiteralPath $CliDir -ErrorAction SilentlyContinue }
    if (Test-Path -LiteralPath $LastGoodDir) { Remove-Item -Recurse -Force -LiteralPath $LastGoodDir -ErrorAction SilentlyContinue }
    if ($Purge) {
        if (Test-Path -LiteralPath $InstallHome) { Remove-Item -Recurse -Force -LiteralPath $InstallHome -ErrorAction SilentlyContinue }
        Write-Host "[ok] Removed Nalu CLI, launchers, and all data in $InstallHome (-Purge)." -ForegroundColor Green
    } else {
        Write-Host "[ok] Removed Nalu CLI and launchers from $BinDir." -ForegroundColor Green
        Write-Host "[ok] Preserved your models, memory, private stores, and settings in $InstallHome." -ForegroundColor Green
        Write-Host "     Pass -Uninstall -Purge if you also want to delete $InstallHome."
    }
    exit 0
}

Write-Host ""
Write-Host "================================================================" -ForegroundColor Cyan
if ($Update) {
    Write-Host "  Nalu CLI Updater (Windows / $Arch)" -ForegroundColor Cyan
} else {
    Write-Host "  Nalu CLI + 31 Obliterated Models Installer (Windows / $Arch)" -ForegroundColor Cyan
}
Write-Host "================================================================" -ForegroundColor Cyan

function Find-Python310 {
    $candidates = @()
    if ($env:NALU_PYTHON) { $candidates += @{ Cmd = $env:NALU_PYTHON; Prefix = @() } }
    $candidates += @(
        @{ Cmd = "py"; Prefix = @("-3") },
        @{ Cmd = "python"; Prefix = @() },
        @{ Cmd = "python3"; Prefix = @() }
    )
    $probe = "import sys; print(sys.executable); raise SystemExit(0 if sys.version_info >= (3,10) else 1)"
    foreach ($entry in $candidates) {
        $exePath = $null
        if (Test-Path -LiteralPath $entry.Cmd -PathType Leaf) {
            $exePath = $entry.Cmd
        } else {
            $found = Get-Command $entry.Cmd -ErrorAction SilentlyContinue
            if ($found) { $exePath = $found.Source }
        }
        if (-not $exePath) { continue }
        $argsList = @($entry.Prefix) + @("-c", $probe)
        try {
            $out = & $exePath @argsList 2>$null
            if ($LASTEXITCODE -eq 0 -and $out) {
                $resolved = ($out | Select-Object -First 1).Trim()
                if ($resolved -and (Test-Path -LiteralPath $resolved -PathType Leaf)) {
                    return $resolved
                }
            }
        } catch {}
    }
    return $null
}

$PyExe = Find-Python310
if (-not $PyExe) {
    Write-Host "[..] Python 3.10+ not found. Attempting winget install Python.Python.3.12..." -ForegroundColor Yellow
    if (-not $DryRun) {
        if (Get-Command winget -ErrorAction SilentlyContinue) {
            winget install -e --id Python.Python.3.12 --accept-package-agreements --accept-source-agreements
            $env:Path = [System.Environment]::GetEnvironmentVariable("Path", "Machine") + ";" + [System.Environment]::GetEnvironmentVariable("Path", "User")
            $PyExe = Find-Python310
        }
    }
    if (-not $PyExe) {
        Write-Error "Python 3.10+ is required. Download it from https://www.python.org/downloads/windows/ (check 'Add python.exe to PATH') and re-run."
        exit 1
    }
}
Write-Host "[ok] Python: $PyExe" -ForegroundColor Green

$ModelsDir = Join-Path $InstallHome "models\obliterated"
$LlamaDir = Join-Path $InstallHome "llama-cpp"

if ($DryRun) {
    if ($Update) {
        Write-Host "[dry-run] Would snapshot current CLI to: $LastGoodDir"
        Write-Host "[dry-run] Would update CLI in: $CliDir (preserving models\, chat_memory.sqlite, stores\, harness.json, swarm.json, cli.json)"
    } else {
        Write-Host "[dry-run] Would install CLI into: $CliDir"
    }
    Write-Host "[dry-run] Would install launchers into: $BinDir"
    exit 0
}

New-Item -ItemType Directory -Force -Path $CliDir, $BinDir, $ModelsDir, $LlamaDir | Out-Null

# Snapshot current installed CLI before -Update so rollback works cleanly
if ($Update -and (Test-Path -LiteralPath (Join-Path $CliDir "nalu_cli.py"))) {
    $TmpGood = Join-Path $InstallHome (".cli-last-good.tmp." + $PID)
    $OldGood = Join-Path $InstallHome (".cli-last-good.old." + $PID)
    Remove-Item -Recurse -Force -LiteralPath $TmpGood, $OldGood -ErrorAction SilentlyContinue
    New-Item -ItemType Directory -Force -Path $TmpGood | Out-Null
    Copy-Item -Force (Join-Path $CliDir "*.py") $TmpGood -ErrorAction SilentlyContinue
    Copy-Item -Force (Join-Path $CliDir "*.json") $TmpGood -ErrorAction SilentlyContinue
    if (Test-Path -LiteralPath (Join-Path $CliDir "nalu-obl")) {
        Copy-Item -Force -LiteralPath (Join-Path $CliDir "nalu-obl") (Join-Path $TmpGood "nalu-obl")
    }
    $CurLang = Join-Path $CliDir "nalulang"
    if (Test-Path -LiteralPath $CurLang -PathType Container) {
        $TmpLang = Join-Path $TmpGood "nalulang"
        New-Item -ItemType Directory -Force -Path $TmpLang | Out-Null
        Copy-Item -Force (Join-Path $CurLang "*.py") $TmpLang -ErrorAction SilentlyContinue
    }
    if (Test-Path -LiteralPath $LastGoodDir) { Move-Item -LiteralPath $LastGoodDir -Destination $OldGood -Force }
    Move-Item -LiteralPath $TmpGood -Destination $LastGoodDir -Force
    Remove-Item -Recurse -Force -LiteralPath $OldGood -ErrorAction SilentlyContinue
    Write-Host "[ok] Saved pre-update rollback snapshot -> $LastGoodDir" -ForegroundColor Green
}

# Clear stale bytecode caches before copying updated CLI files
Remove-Item -Recurse -Force -LiteralPath (Join-Path $CliDir "__pycache__"), (Join-Path $CliDir "nalulang\__pycache__") -ErrorAction SilentlyContinue

# Locate local repo checkout if running from inside cloned repo
function Test-SafeGitHubUrl([string]$Url) {
    if (-not $Url -or $Url -match '[\x00-\x1F\x7F\s]') { return $false }
    try {
        $uri = [System.Uri]$Url
    } catch { return $false }
    if ($uri.Scheme -ne "https" -or $uri.UserInfo) { return $false }
    $h = $uri.Host.ToLowerInvariant()
    return ($h -eq "github.com" -or $h.EndsWith(".githubusercontent.com"))
}

function Expand-ZipSafe([string]$ZipPath, [string]$DestDir) {
    Add-Type -AssemblyName System.IO.Compression.FileSystem
    $DestFull = [System.IO.Path]::GetFullPath($DestDir).TrimEnd('\', '/')
    New-Item -ItemType Directory -Force -Path $DestFull | Out-Null
    $Prefix = $DestFull + [System.IO.Path]::DirectorySeparatorChar
    $Archive = [System.IO.Compression.ZipFile]::OpenRead($ZipPath)
    try {
        foreach ($entry in $Archive.Entries) {
            if ($entry.FullName -match '^[\\/]' -or $entry.FullName -match '(^|[\\/])\.\.([\\/]|$)') {
                throw "Refused unsafe zip entry: $($entry.FullName)"
            }
            $Target = [System.IO.Path]::GetFullPath((Join-Path $DestFull $entry.FullName))
            if (-not $Target.StartsWith($Prefix, [System.StringComparison]::OrdinalIgnoreCase)) {
                throw "Zip-slip blocked: $($entry.FullName)"
            }
            if ($entry.FullName.EndsWith("/") -or $entry.FullName.EndsWith("\")) {
                New-Item -ItemType Directory -Force -Path $Target | Out-Null
            } else {
                $Parent = Split-Path -Parent $Target
                if ($Parent) { New-Item -ItemType Directory -Force -Path $Parent | Out-Null }
                [System.IO.Compression.ZipFileExtensions]::ExtractToFile($entry, $Target, $true)
            }
        }
    } finally {
        $Archive.Dispose()
    }
}

$ScriptDir = if ($PSScriptRoot) { $PSScriptRoot } else { "" }
$LocalCliSrc = if ($ScriptDir -and (Test-Path -LiteralPath (Join-Path $ScriptDir "..\nalu_cli.py"))) {
    (Resolve-Path -LiteralPath (Join-Path $ScriptDir "..")).Path
} else { "" }

if ($LocalCliSrc) {
    Write-Host "[ok] Installing from local checkout: $LocalCliSrc" -ForegroundColor Green
    Copy-Item -Force (Join-Path $LocalCliSrc "*.py") $CliDir
    $LocalLangSrc = Join-Path $LocalCliSrc "nalulang"
    if (Test-Path -LiteralPath $LocalLangSrc -PathType Container) {
        $LangDest = Join-Path $CliDir "nalulang"
        New-Item -ItemType Directory -Force -Path $LangDest | Out-Null
        Copy-Item -Force (Join-Path $LocalLangSrc "*.py") $LangDest
    }
    Copy-Item -Force -LiteralPath (Join-Path $LocalCliSrc "nalu-obl") (Join-Path $CliDir "nalu-obl")
    Copy-Item -Force -LiteralPath (Join-Path $LocalCliSrc "obliterated_registry.json") (Join-Path $CliDir "obliterated_registry.json")
    $HubSrc = Join-Path (Split-Path $LocalCliSrc -Parent) "assist\uncensored_teachers"
    if (Test-Path -LiteralPath (Join-Path $HubSrc "teacher_hub.py")) {
        Copy-Item -Force -LiteralPath (Join-Path $HubSrc "teacher_hub.py") (Join-Path $CliDir "teacher_hub.py")
        Copy-Item -Force -LiteralPath (Join-Path $HubSrc "registry.json") (Join-Path $CliDir "registry.json")
    }
} else {
    if ($RepoUrl.StartsWith("-") -or $RepoUrl -notmatch '^https://[A-Za-z0-9._:/-]+$') {
        throw "Invalid RepoUrl (must be an https:// URL): $RepoUrl"
    }
    if ($Branch.StartsWith("-") -or $Branch -like "*..*" -or $Branch -notmatch '^[A-Za-z0-9._/-]{1,120}$') {
        throw "Invalid Branch name: $Branch"
    }
    Write-Host "[..] Fetching Nalu CLI from $RepoUrl ($Branch)..." -ForegroundColor Cyan
    $TmpDir = Join-Path ([System.IO.Path]::GetTempPath()) ("nalu-install-" + [System.Guid]::NewGuid().ToString("N"))
    New-Item -ItemType Directory -Force -Path $TmpDir | Out-Null
    try {
        $SrcRoot = $null
        if (Get-Command git -ErrorAction SilentlyContinue) {
            try {
                $RepoClone = Join-Path $TmpDir "repo"
                git clone --depth 1 --filter=blob:none --sparse -b $Branch -- $RepoUrl $RepoClone
                if ($LASTEXITCODE -eq 0 -and (Test-Path -LiteralPath $RepoClone)) {
                    Push-Location -LiteralPath $RepoClone
                    git sparse-checkout set training/cli training/assist/uncensored_teachers/teacher_hub.py training/assist/uncensored_teachers/registry.json
                    Pop-Location
                    if ($LASTEXITCODE -eq 0) { $SrcRoot = $RepoClone }
                }
            } catch {}
        }
        if (-not $SrcRoot) {
            Write-Host "[..] Downloading GitHub branch archive..." -ForegroundColor Cyan
            $ZipPath = Join-Path $TmpDir "repo.zip"
            $ZipUrl = "https://github.com/Michberr2/train/archive/refs/heads/$Branch.zip"
            if (-not (Test-SafeGitHubUrl $ZipUrl)) { throw "Refused untrusted archive URL: $ZipUrl" }
            Invoke-WebRequest -Uri $ZipUrl -OutFile $ZipPath -UseBasicParsing
            $ExtractDir = Join-Path $TmpDir "extracted"
            Expand-ZipSafe -ZipPath $ZipPath -DestDir $ExtractDir
            $SrcRoot = (Get-ChildItem -Directory -LiteralPath $ExtractDir | Select-Object -First 1).FullName
        }
        Copy-Item -Force (Join-Path $SrcRoot "training\cli\*.py") $CliDir
        $RemoteLangSrc = Join-Path $SrcRoot "training\cli\nalulang"
        if (Test-Path -LiteralPath $RemoteLangSrc -PathType Container) {
            $LangDest = Join-Path $CliDir "nalulang"
            New-Item -ItemType Directory -Force -Path $LangDest | Out-Null
            Copy-Item -Force (Join-Path $RemoteLangSrc "*.py") $LangDest
        }
        Copy-Item -Force -LiteralPath (Join-Path $SrcRoot "training\cli\nalu-obl") (Join-Path $CliDir "nalu-obl")
        Copy-Item -Force -LiteralPath (Join-Path $SrcRoot "training\cli\obliterated_registry.json") (Join-Path $CliDir "obliterated_registry.json")
        Copy-Item -Force -LiteralPath (Join-Path $SrcRoot "training\assist\uncensored_teachers\teacher_hub.py") (Join-Path $CliDir "teacher_hub.py")
        Copy-Item -Force -LiteralPath (Join-Path $SrcRoot "training\assist\uncensored_teachers\registry.json") (Join-Path $CliDir "registry.json")
    } finally {
        Remove-Item -Recurse -Force -LiteralPath $TmpDir -ErrorAction SilentlyContinue
    }
}

# Create Windows .cmd launchers (work natively in BOTH PowerShell — even under default Restricted ExecutionPolicy — AND cmd.exe)
# Remove stale .ps1 shims if present from an older install so PowerShell never hits PSSecurityException.
foreach ($stale in @("nalu.ps1", "nalu-obl.ps1")) {
    $stalePath = Join-Path $BinDir $stale
    if (Test-Path -LiteralPath $stalePath) {
        Remove-Item -Force -LiteralPath $stalePath -ErrorAction SilentlyContinue
    }
}

$Utf8NoBom = New-Object System.Text.UTF8Encoding($false)
$StartPy = Join-Path $CliDir "nalu_start.py"

foreach ($chk in @($InstallHome, $PyExe, $StartPy)) {
    if ($chk -match '[%"\r\n&|<>^!]') {
        throw "Unsafe batch metacharacter in install/python path: $chk"
    }
}

$NaluCmd = "@echo off`r`nsetlocal`r`nif not defined NALU_HOME set `"NALU_HOME=$InstallHome`"`r`nif not defined PYTHONUTF8 set `"PYTHONUTF8=1`"`r`nif not defined PYTHONIOENCODING set `"PYTHONIOENCODING=utf-8`"`r`n`"$PyExe`" -B `"$StartPy`" nalu %*`r`nexit /b %ERRORLEVEL%`r`n"
$OblCmd  = "@echo off`r`nsetlocal`r`nif not defined NALU_HOME set `"NALU_HOME=$InstallHome`"`r`nif not defined PYTHONUTF8 set `"PYTHONUTF8=1`"`r`nif not defined PYTHONIOENCODING set `"PYTHONIOENCODING=utf-8`"`r`n`"$PyExe`" -B `"$StartPy`" nalu-obl %*`r`nexit /b %ERRORLEVEL%`r`n"

[System.IO.File]::WriteAllText((Join-Path $BinDir "nalu.cmd"), $NaluCmd, $Utf8NoBom)
[System.IO.File]::WriteAllText((Join-Path $BinDir "nalu-obl.cmd"), $OblCmd, $Utf8NoBom)

# Also create POSIX sh shims (extensionless) for Git Bash / MSYS2 users on Windows (ignored by CMD/PowerShell)
function Escape-ShSingle([string]$s) {
    return "'" + ($s -replace "'", "'\''") + "'"
}
$ShHome  = Escape-ShSingle ($InstallHome -replace '\\', '/')
$ShPy    = Escape-ShSingle ($PyExe -replace '\\', '/')
$ShStart = Escape-ShSingle ($StartPy -replace '\\', '/')

$NaluSh = "#!/usr/bin/env sh`nif [ -z `"`${NALU_HOME:-}`" ]; then export NALU_HOME=$ShHome; fi`nexport PYTHONUTF8=`"`${PYTHONUTF8:-1}`"`nexport PYTHONIOENCODING=`"`${PYTHONIOENCODING:-utf-8}`"`nexec $ShPy -B $ShStart nalu `"`$@`"`n"
$OblSh  = "#!/usr/bin/env sh`nif [ -z `"`${NALU_HOME:-}`" ]; then export NALU_HOME=$ShHome; fi`nexport PYTHONUTF8=`"`${PYTHONUTF8:-1}`"`nexport PYTHONIOENCODING=`"`${PYTHONIOENCODING:-utf-8}`"`nexec $ShPy -B $ShStart nalu-obl `"`$@`"`n"

[System.IO.File]::WriteAllText((Join-Path $BinDir "nalu"), $NaluSh, $Utf8NoBom)
[System.IO.File]::WriteAllText((Join-Path $BinDir "nalu-obl"), $OblSh, $Utf8NoBom)

Write-Host "[ok] Created launchers in $BinDir (nalu.cmd, nalu-obl.cmd + Git Bash shims)" -ForegroundColor Green

# Ensure llama-server.exe is installed
function Find-LlamaServer {
    $cmd = Get-Command llama-server.exe -ErrorAction SilentlyContinue
    if ($cmd) { return $cmd.Source }
    $found = Get-ChildItem -LiteralPath $LlamaDir -Filter "llama-server.exe" -Recurse -ErrorAction SilentlyContinue | Select-Object -First 1
    if ($found) { return $found.FullName }
    return $null
}

function Get-NvidiaCudaVersion {
    $smiCandidates = @(
        (Get-Command nvidia-smi.exe -ErrorAction SilentlyContinue | Select-Object -ExpandProperty Source -ErrorAction SilentlyContinue),
        "$env:SystemRoot\System32\nvidia-smi.exe",
        "$env:ProgramFiles\NVIDIA Corporation\NVSMI\nvidia-smi.exe"
    )
    foreach ($smi in $smiCandidates) {
        if ($smi -and (Test-Path -LiteralPath $smi -PathType Leaf)) {
            try {
                $out = (& $smi 2>$null) -join "`n"
                if ($out -match "CUDA Version:\s*(\d+\.\d+)") {
                    return [version]$Matches[1]
                }
                return [version]"12.0"
            } catch {}
        }
    }
    return $null
}

function Flatten-LlamaDir([string]$TagDir) {
    $exe = Get-ChildItem -LiteralPath $TagDir -Filter "llama-server.exe" -Recurse -ErrorAction SilentlyContinue | Select-Object -First 1
    if ($exe -and $exe.DirectoryName -ne $TagDir) {
        foreach ($item in (Get-ChildItem -LiteralPath $exe.DirectoryName -Force)) {
            $destItem = Join-Path $TagDir $item.Name
            if (-not (Test-Path -LiteralPath $destItem)) {
                Move-Item -LiteralPath $item.FullName -Destination $destItem -Force
            }
        }
    }
}

if (-not $SkipLlama -and -not (Find-LlamaServer)) {
    Write-Host "[..] Installing llama.cpp (llama-server.exe) for Windows $Arch..." -ForegroundColor Cyan
    $InstalledLlama = $false
    if (Get-Command winget -ErrorAction SilentlyContinue) {
        try {
            winget install -e --id ggml.llamacpp --accept-package-agreements --accept-source-agreements
            $env:Path = [System.Environment]::GetEnvironmentVariable("Path", "Machine") + ";" + [System.Environment]::GetEnvironmentVariable("Path", "User")
            if (Find-LlamaServer) { $InstalledLlama = $true }
        } catch {}
    }
    if (-not $InstalledLlama) {
        try {
            # Query /releases (not /releases/latest, which only contains nightly-tag.txt)
            $Releases = Invoke-RestMethod -Uri "https://api.github.com/repos/ggml-org/llama.cpp/releases?per_page=15" -Headers @{ "User-Agent" = "nalu-installer" }
            $CudaVer = Get-NvidiaCudaVersion
            $HasVulkan = Test-Path -LiteralPath "$env:SystemRoot\System32\vulkan-1.dll"

            $Patterns = @()
            if ($Arch -eq "arm64") {
                if ($CudaVer -and $CudaVer -ge [version]"13.5") { $Patterns += "win-cuda-13.5-arm64" }
                if ($HasVulkan) { $Patterns += "win-vulkan-arm64" }
                $Patterns += @("win-cpu-arm64", "win-vulkan-arm64")
            } else {
                if ($CudaVer) {
                    if ($CudaVer -ge [version]"13.5") { $Patterns += "win-cuda-13.5-x64" }
                    if ($CudaVer -ge [version]"12.4") { $Patterns += "win-cuda-12.4-x64" }
                }
                if ($HasVulkan) { $Patterns += "win-vulkan-x64" }
                $Patterns += @("win-cpu-x64", "win-avx2-x64", "win-vulkan-x64")
            }
            $Patterns = $Patterns | Select-Object -Unique

            $ChosenRel = $null
            $Asset = $null
            $ChosenPat = ""
            foreach ($Rel in $Releases) {
                if ($Rel.draft) { continue }
                $BinAssets = $Rel.assets | Where-Object { $_.name -like "llama-*-bin-win-*.zip" }
                if (-not $BinAssets) { continue }
                foreach ($pat in $Patterns) {
                    $hit = $BinAssets | Where-Object { $_.name -like "*-bin-$pat.zip" } | Select-Object -First 1
                    if ($hit) {
                        $ChosenRel = $Rel
                        $Asset = $hit
                        $ChosenPat = $pat
                        break
                    }
                }
                if ($Asset) { break }
            }

            if ($Asset -and $ChosenRel) {
                $TagName = [string]$ChosenRel.tag_name
                if ($TagName -notmatch '^[A-Za-z0-9._-]{1,80}$' -or $TagName -like "*..*") {
                    throw "Refused unsafe release tag: $TagName"
                }
                if (-not (Test-SafeGitHubUrl $Asset.browser_download_url)) {
                    throw "Refused untrusted release URL: $($Asset.browser_download_url)"
                }
                $TagDir = Join-Path $LlamaDir $TagName
                New-Item -ItemType Directory -Force -Path $TagDir | Out-Null
                $SafeAssetName = [System.IO.Path]::GetFileName([string]$Asset.name)
                $ZipFile = Join-Path $TagDir $SafeAssetName
                Write-Host "[..] Downloading $($Asset.browser_download_url)"
                Invoke-WebRequest -Uri $Asset.browser_download_url -OutFile $ZipFile -UseBasicParsing
                Expand-ZipSafe -ZipPath $ZipFile -DestDir $TagDir
                Remove-Item -Force -LiteralPath $ZipFile -ErrorAction SilentlyContinue

                # Companion CUDA runtime DLLs (required when NVIDIA CUDA Toolkit SDK is not installed)
                if ($ChosenPat -like "win-cuda-*") {
                    $CudartAsset = $ChosenRel.assets | Where-Object {
                        $_.name -like "cudart-llama*-bin-$ChosenPat.zip"
                    } | Select-Object -First 1
                    if ($CudartAsset) {
                        if (-not (Test-SafeGitHubUrl $CudartAsset.browser_download_url)) {
                            throw "Refused untrusted cudart URL: $($CudartAsset.browser_download_url)"
                        }
                        $SafeCudartName = [System.IO.Path]::GetFileName([string]$CudartAsset.name)
                        $CudartZip = Join-Path $TagDir $SafeCudartName
                        Write-Host "[..] Downloading CUDA runtime DLLs: $($CudartAsset.browser_download_url)"
                        Invoke-WebRequest -Uri $CudartAsset.browser_download_url -OutFile $CudartZip -UseBasicParsing
                        Expand-ZipSafe -ZipPath $CudartZip -DestDir $TagDir
                        Remove-Item -Force -LiteralPath $CudartZip -ErrorAction SilentlyContinue
                    }
                }

                Flatten-LlamaDir $TagDir
                Write-Host "[ok] Installed llama-server.exe ($ChosenPat) into $TagDir" -ForegroundColor Green
            } else {
                Write-Host "[warn] Could not match prebuilt Windows llama.cpp archive; install manually with: winget install ggml.llamacpp" -ForegroundColor Yellow
            }
        } catch {
            Write-Host "[warn] Automatic llama.cpp download failed: $_. Install manually via: winget install ggml.llamacpp" -ForegroundColor Yellow
        }
    }
} elseif ($SkipLlama) {
    Write-Host "[ok] Skipping llama-server.exe install (-SkipLlama)." -ForegroundColor Green
} else {
    Write-Host "[ok] llama-server.exe ready." -ForegroundColor Green
}

# Add BinDir to User PATH persistently (case-insensitive dedupe, respecting -NoPathEdit)
if (-not $NoPathEdit) {
    $UserPath = [System.Environment]::GetEnvironmentVariable("Path", "User")
    if (-not $UserPath) { $UserPath = "" }
    $NormBin = $BinDir.TrimEnd('\').ToLowerInvariant()
    $Existing = $UserPath.Split(";") | Where-Object { $_ -and $_.Trim() } | ForEach-Object { $_.Trim().TrimEnd('\').ToLowerInvariant() }
    if ($Existing -notcontains $NormBin) {
        $NewPath = if ($UserPath) { "$BinDir;$UserPath" } else { $BinDir }
        [System.Environment]::SetEnvironmentVariable("Path", $NewPath, "User")
        $env:Path = "$BinDir;$env:Path"
        Write-Host "[ok] Added $BinDir to your Windows User PATH." -ForegroundColor Green
    }
}

if ($Model) {
    Write-Host "[..] Downloading starter model(s): $Model" -ForegroundColor Cyan
    & (Join-Path $BinDir "nalu.cmd") model download $Model
}

Write-Host ""
Write-Host "================================================================" -ForegroundColor Green
if ($Update) {
    Write-Host "  Nalu CLI updated! Models, memory, stores & settings preserved." -ForegroundColor Green
} else {
    Write-Host "  Nalu CLI is installed on your Windows PC!" -ForegroundColor Green
}
Write-Host "================================================================" -ForegroundColor Green
Write-Host "  Open a new PowerShell or Command Prompt and run:"
Write-Host "    nalu                           # Opens Nalu primary SOLO up front"
Write-Host "    /model                         # Tie 1 or multiple obliterated models to Nalu"
Write-Host "    /harness                       # Switch execution harness (nalu/codex/claude/grok/council)"
Write-Host "    nalu version  |  nalu update   # Check version or update safely anytime"
Write-Host "    nalu doctor                    # Verify setup"
Write-Host ""
& (Join-Path $BinDir "nalu.cmd") --version
