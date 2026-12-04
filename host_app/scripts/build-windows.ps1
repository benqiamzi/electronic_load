param([string]$Python = "python")

$ErrorActionPreference = "Stop"
$hostRoot = Split-Path -Parent $PSScriptRoot
Push-Location $hostRoot
try {
    $version = & $Python -c "import platform; from electronic_load_gui import __version__; print(__version__) if platform.system() == 'Windows' and platform.machine() == 'AMD64' else exit(1)"
    if ($LASTEXITCODE -ne 0 -or $version -notmatch '^\d+\.\d+\.\d+$') {
        throw "The release requires Windows x64 Python and a numeric app version."
    }

    $exampleSource = Join-Path $hostRoot "electronic_load_gui/examples"
    & $Python -m PyInstaller --noconfirm --clean --windowed --onedir --name ElectronicLoadHost `
        --specpath build --workpath build/pyinstaller --distpath dist `
        --add-data "${exampleSource}:electronic_load_gui/examples" run.py
    if ($LASTEXITCODE -ne 0) { throw "PyInstaller failed." }

    $bundle = (Resolve-Path "dist/ElectronicLoadHost").Path
    $example = "_internal/electronic_load_gui/examples/usb-pd-negotiation.drpd"
    if (-not (Test-Path -LiteralPath (Join-Path $bundle $example) -PathType Leaf)) {
        throw "The bundled USB PD example is missing."
    }
    Copy-Item -LiteralPath (Join-Path $hostRoot "../LICENSE") -Destination $bundle
    Copy-Item -LiteralPath "README.md" -Destination $bundle
    Copy-Item -LiteralPath "docs" -Destination $bundle -Recurse
    & $Python scripts/collect-notices.py $bundle
    if ($LASTEXITCODE -ne 0) { throw "License collection failed." }

    $application = Join-Path $bundle "ElectronicLoadHost.exe"
    $process = Start-Process -FilePath $application -ArgumentList "--smoke-test" -WorkingDirectory $bundle -WindowStyle Hidden -PassThru
    try {
        if (-not $process.WaitForExit(20000)) {
            $process.Kill()
            throw "The packaged application did not exit after its startup check."
        }
        if ($process.ExitCode -ne 0) {
            throw "The packaged application failed its startup check (exit $($process.ExitCode))."
        }
    } finally {
        $process.Dispose()
    }

    $archiveName = "ElectronicLoadHost-$version-windows-x64.zip"
    $archive = Join-Path (Resolve-Path "dist").Path $archiveName
    Compress-Archive -LiteralPath $bundle -DestinationPath $archive -CompressionLevel Optimal -Force
    $hash = (Get-FileHash -LiteralPath $archive -Algorithm SHA256).Hash.ToLowerInvariant()
    Set-Content -LiteralPath "$archive.sha256" -Encoding ascii -Value "$hash  $archiveName"
    Write-Output $archive
} finally {
    Pop-Location
}
