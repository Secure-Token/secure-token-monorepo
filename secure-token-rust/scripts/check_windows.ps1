# Run from a normal PowerShell session with PostgreSQL 18 and Python on PATH.
$ErrorActionPreference = 'Stop'
Push-Location (Split-Path $PSScriptRoot)
try {
    if (Test-Path '.toolchain/cargo/bin/cargo.exe') {
        $env:CARGO_HOME = "$PWD/.toolchain/cargo"
        $env:RUSTUP_HOME = "$PWD/.toolchain/rustup"
        $env:PATH = "$PWD/.toolchain/cargo/bin;$PWD/.toolchain/w64devkit/bin;$env:PATH"
        $env:RUSTUP_TOOLCHAIN = 'stable-x86_64-pc-windows-gnu'
        $env:RUSTFLAGS = '-Clink-self-contained=yes'
        $env:CARGO_PROFILE_DEV_DEBUG = '0'
        $env:CARGO_BUILD_JOBS = '4'
    }
    cargo fmt --all --check
    if ($LASTEXITCODE) {throw 'Formatting check failed'}
    & "$PSScriptRoot/install_rtk.ps1"
    cargo build --locked --workspace
    if ($LASTEXITCODE) {throw 'Build failed'}
    cargo test --locked --workspace
    if ($LASTEXITCODE) {throw 'Unit tests failed'}
    cargo clippy --locked --workspace --all-targets -- -D warnings
    if ($LASTEXITCODE) {throw 'Lint failed'}
    python tests/windows_integration.py
    if ($LASTEXITCODE) {throw 'Integration checks failed'}
} finally {
    Pop-Location
}
