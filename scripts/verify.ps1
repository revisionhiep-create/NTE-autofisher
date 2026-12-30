param(
    [switch]$WithReleaseBuild
)

$ErrorActionPreference = "Stop"

$RepoRoot = Split-Path -Parent $PSScriptRoot
$RustDir = Join-Path $RepoRoot "nte-fisher-rs"

$CargoBin = Join-Path $env:USERPROFILE ".cargo\bin"
if (Test-Path $CargoBin) {
    $env:Path = "$CargoBin;" + $env:Path
}

Write-Host "=== Running Rust tests ==="
Push-Location $RustDir
try {
    cargo test
    if ($LASTEXITCODE -ne 0) {
        throw "cargo test failed with exit code $LASTEXITCODE"
    }

    if ($WithReleaseBuild) {
        Write-Host "=== Building Rust release binary ==="
        $KitsBin = "C:\Program Files (x86)\Windows Kits\10\bin"
        if (Test-Path $KitsBin) {
            $LatestRc = Get-ChildItem -Path $KitsBin -Directory |
                Sort-Object Name -Descending |
                ForEach-Object { Join-Path $_.FullName "x64\rc.exe" } |
                Where-Object { Test-Path $_ } |
                Select-Object -First 1
            if ($LatestRc) {
                $RcDir = Split-Path -Parent $LatestRc
                $env:Path = "$RcDir;" + $env:Path
                Write-Host "Using rc.exe from $RcDir"
            }
        }

        cargo build --release
        if ($LASTEXITCODE -ne 0) {
            throw "cargo build --release failed with exit code $LASTEXITCODE"
        }

        $BuiltExe = Join-Path $RustDir "target\release\nte-fisher-rs.exe"
        $DestExe = Join-Path $RepoRoot "NTE Auto-Fisher.exe"
        Copy-Item -Force $BuiltExe $DestExe
        Write-Host "Updated $DestExe"
    }
} finally {
    Pop-Location
}

$VenvPython = Join-Path $RepoRoot ".venv\Scripts\python.exe"
if (Test-Path $VenvPython) {
    Write-Host "=== Running Python tests ==="
    Push-Location $RepoRoot
    try {
        & $VenvPython -m pytest -v tests
        if ($LASTEXITCODE -ne 0) {
            throw "pytest failed with exit code $LASTEXITCODE"
        }
    } finally {
        Pop-Location
    }
} else {
    Write-Host "Skipping Python tests (.venv not found)."
}

Write-Host "=== Verification passed ==="
