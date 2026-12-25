param([ValidateSet('debug','release')][string]$ProfileName='debug')
$ErrorActionPreference='Stop'
$target=Join-Path (Split-Path $PSScriptRoot) 'target'
$dest=Join-Path $target $ProfileName
New-Item -ItemType Directory -Force -Path $dest | Out-Null
$archive=Join-Path $target 'rtk-oss.zip'
$expected='21b784caca5ade58b7db59ef91cd57d6ba453fe16f4416d47351526b0f65ae37'
if (!(Test-Path $archive) -or (Get-FileHash $archive).Hash -ne $expected) {
    Invoke-WebRequest https://github.com/rtk-ai/rtk/releases/download/v1.4.0/rtk-oss-x86_64-pc-windows-msvc.zip -OutFile $archive
}
if ((Get-FileHash $archive).Hash -ne $expected) {throw 'RTK archive checksum mismatch'}
Expand-Archive $archive "$target/rtk-v140" -Force
Copy-Item "$target/rtk-v140/rtk.exe" "$dest/rtk-oss.exe" -Force
Copy-Item "$target/rtk-v140/LICENSE" "$dest/RTK-LICENSE" -Force
& "$dest/rtk-oss.exe" pipe --help | Out-Null
if ($LASTEXITCODE) {throw 'RTK pipe unavailable'}
