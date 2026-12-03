# Install divan on Windows:
#   irm https://raw.githubusercontent.com/tnunamak/divan/main/install.ps1 | iex
# Or download first, then run:
#   irm https://raw.githubusercontent.com/tnunamak/divan/main/install.ps1 -OutFile install.ps1; .\install.ps1
# Options: -Agents, -DryRun, -Help
[CmdletBinding()]
param(
    [switch]$Agents,
    [switch]$DryRun,
    [switch]$Help
)

$ErrorActionPreference = 'Stop'
$Package = 'divan-cli'
$UvInstaller = 'https://astral.sh/uv/install.ps1'

function Say([string]$Message) { Write-Host "  $Message" }
function Err([string]$Message) { Write-Error "  error: $Message" }

function Show-Help {
    @"
Usage: install.ps1 [-Agents] [-DryRun] [-Help]

Installs divan (the "$Package" package) with uv. If uv is missing, installs
it first with the official uv installer, without editing your PowerShell profile.
Run it again to upgrade.

  -Agents    Also run 'divan agent setup -y' to add the divan plugin to the
             coding agents found on this machine.
  -DryRun    Print what would happen; change nothing.
  -Help      Show this help.
"@ | Write-Host
}

function Invoke-Step {
    param([string]$Exe, [string[]]$StepArgs)
    if ($DryRun) {
        Say "[dry-run] would run: $Exe $($StepArgs -join ' ')"
        return
    }
    & $Exe @StepArgs
    if ($LASTEXITCODE -ne 0) {
        throw "command failed ($LASTEXITCODE): $Exe $($StepArgs -join ' ')"
    }
}

if ($Help) {
    Show-Help
    return
}

$binDir = Join-Path $HOME '.local\bin'
if (($env:Path -split ';') -notcontains $binDir) {
    $env:Path = "$binDir;$env:Path"
}

if (-not (Get-Command uv -ErrorAction SilentlyContinue)) {
    Say 'uv not found; installing it with the official installer (PowerShell profile is left alone).'
    if ($DryRun) {
        Say "[dry-run] would download $UvInstaller to a temporary file and run it with UV_NO_MODIFY_PATH=1"
    } else {
        $tmp = Join-Path ([IO.Path]::GetTempPath()) "uv-install-$([Guid]::NewGuid().ToString('N')).ps1"
        try {
            Invoke-WebRequest -Uri $UvInstaller -OutFile $tmp -UseBasicParsing
            if (-not (Test-Path $tmp) -or (Get-Item $tmp).Length -eq 0) {
                throw 'the uv installer download was empty'
            }
            $prevNoModify = $env:UV_NO_MODIFY_PATH
            try {
                $env:UV_NO_MODIFY_PATH = '1'
                & powershell -NoProfile -ExecutionPolicy Bypass -File $tmp
                if ($LASTEXITCODE -ne 0) { throw 'the uv installer failed' }
            } finally {
                if ($null -eq $prevNoModify) { Remove-Item Env:UV_NO_MODIFY_PATH -ErrorAction SilentlyContinue }
                else { $env:UV_NO_MODIFY_PATH = $prevNoModify }
            }
        } finally {
            Remove-Item -LiteralPath $tmp -Force -ErrorAction SilentlyContinue
        }
        if (-not (Get-Command uv -ErrorAction SilentlyContinue)) {
            throw "uv installed but not found in $binDir"
        }
    }
}

$installed = $false
if (-not $DryRun) {
    $list = & uv tool list 2>$null
    if ($LASTEXITCODE -eq 0 -and ($list | Select-String -Pattern "^$([regex]::Escape($Package)) " -Quiet)) {
        $installed = $true
    }
}

if ($installed) {
    Say "$Package is installed; upgrading."
    Invoke-Step 'uv' @('tool', 'upgrade', $Package)
} else {
    Invoke-Step 'uv' @('tool', 'install', $Package)
}

$toolBin = $binDir
if (-not $DryRun) {
    $resolved = (& uv tool dir --bin 2>$null)
    if ($LASTEXITCODE -eq 0 -and $resolved) {
        $toolBin = ($resolved | Select-Object -First 1).Trim()
    }
}

if ($Agents) {
    $divanExe = Join-Path $toolBin 'divan.exe'
    if (-not (Test-Path $divanExe)) { $divanExe = 'divan' }
    Invoke-Step $divanExe @('agent', 'setup', '-y')
}

if (-not $DryRun) {
    Say "divan is installed in $toolBin."
    Say "If 'divan' is not found, add that folder to your User PATH:"
    Say "  [Environment]::SetEnvironmentVariable('Path', `$env:Path + ';$toolBin', 'User')"
    if (-not $Agents) {
        Say 'Next: divan join <git-url>   then   divan agent setup'
    }
}
