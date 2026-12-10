$ErrorActionPreference = "Stop"

$RepoRoot = Split-Path -Parent $PSScriptRoot
$SdkDir = Join-Path $RepoRoot "vendor/PY32F0xx_Firmware"
$RepoUrl = "https://github.com/OpenPuya/PY32F0xx_Firmware.git"

$LockLines = Get-Content (Join-Path $RepoRoot "sdk.lock")
$CommitLine = $LockLines | Where-Object { $_ -like "commit=*" } | Select-Object -First 1
if (-not $CommitLine) {
    throw "sdk.lock does not contain commit=..."
}
$SdkCommit = $CommitLine.Substring("commit=".Length)

if (-not (Get-Command git -ErrorAction SilentlyContinue)) {
    throw "Git was not found. Install Git for Windows and reopen the terminal."
}

if (Test-Path (Join-Path $SdkDir ".git")) {
    Write-Host "Updating pinned Puya SDK checkout..."
    & git -C $SdkDir remote set-url origin $RepoUrl
}
else {
    if (Test-Path $SdkDir) {
        $Existing = Get-ChildItem -Force $SdkDir -ErrorAction SilentlyContinue
        if ($Existing) {
            throw "SDK directory exists but is not a Git checkout: $SdkDir. Move it aside, then rerun."
        }
    }
    New-Item -ItemType Directory -Force -Path $SdkDir | Out-Null
    & git -C $SdkDir init
    if ($LASTEXITCODE -ne 0) { throw "git init failed." }
    & git -C $SdkDir remote add origin $RepoUrl
    if ($LASTEXITCODE -ne 0) { throw "git remote add failed." }
}

& git -C $SdkDir fetch --depth 1 origin $SdkCommit
if ($LASTEXITCODE -ne 0) { throw "Failed to fetch Puya SDK commit $SdkCommit." }

& git -C $SdkDir checkout --detach FETCH_HEAD
if ($LASTEXITCODE -ne 0) { throw "Failed to checkout Puya SDK commit $SdkCommit." }

Write-Host ""
Write-Host "Puya SDK ready at: $SdkDir"
Write-Host "Pinned commit: $SdkCommit"
