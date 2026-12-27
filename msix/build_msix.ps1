<#
.SYNOPSIS
    Builds the Screen Guard --onedir PyInstaller bundle and packages it into a
    Microsoft Store-ready MSIX (with resources.pri).

.DESCRIPTION
    1. Builds dist\ScreenGuard\ via PyInstaller (--onedir, no UPX).
    2. Generates screenguard.ico, version_info.txt, and all Store PNG assets.
    3. Stages AppxManifest.xml, Assets\, and ScreenGuard\ binaries.
    4. Runs Windows SDK makepri.exe and makeappx.exe (auto-fetching Microsoft's
       official signed Microsoft.Windows.SDK.BuildTools package if the Windows
       SDK isn't installed locally).
    5. Optionally signs with a local self-signed dev cert (-TestSign) for local
       sideload testing. For Microsoft Store submission, upload the unsigned
       .msix directly so Microsoft Partner Center signs it.
#>
[CmdletBinding()]
param(
    [switch]$SkipPyInstaller,
    [switch]$TestSign,
    [string]$IdentityName = "",
    [string]$Publisher = "",
    [string]$PublisherDisplayName = "",
    [string]$Version = "",
    [string]$OutDir = ""
)

Set-StrictMode -Version Latest
$ErrorActionPreference = "Stop"

$MsixDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$RootDir = Split-Path -Parent $MsixDir
$StagingDir = Join-Path $MsixDir "staging"
$AssetsDir = Join-Path $MsixDir "assets"
$DistAppDir = Join-Path $RootDir "dist\ScreenGuard"
$SdkCacheDir = Join-Path $RootDir ".tools\winsdk"
if (-not $OutDir) {
    $OutDir = Join-Path $MsixDir "out"
}

$SdkBuildToolsVersion = "10.0.28000.3231"
$SdkNugetUrl = "https://api.nuget.org/v3-flatcontainer/microsoft.windows.sdk.buildtools/$SdkBuildToolsVersion/microsoft.windows.sdk.buildtools.$SdkBuildToolsVersion.nupkg"

function Find-SdkTool {
    param([string]$ToolName)

    $cmd = Get-Command $ToolName -ErrorAction SilentlyContinue
    if ($cmd) { return $cmd.Source }

    $searchRoots = @(
        "C:\Program Files (x86)\Windows Kits\10\bin",
        (Join-Path $SdkCacheDir "bin")
    )
    foreach ($root in $searchRoots) {
        if (-not (Test-Path $root)) { continue }
        $found = Get-ChildItem -Path $root -Filter $ToolName -Recurse -ErrorAction SilentlyContinue |
            Where-Object { $_.DirectoryName -match "\\x64$" } |
            Sort-Object FullName -Descending |
            Select-Object -First 1
        if ($found) { return $found.FullName }
    }
    return $null
}

function Ensure-SdkTools {
    $makeappx = Find-SdkTool "makeappx.exe"
    $makepri = Find-SdkTool "makepri.exe"
    $signtool = Find-SdkTool "signtool.exe"

    if (-not ($makeappx -and $makepri)) {
        Write-Host "Windows SDK tools not found locally; downloading official Microsoft.Windows.SDK.BuildTools $SdkBuildToolsVersion..."
        New-Item -ItemType Directory -Force -Path $SdkCacheDir | Out-Null
        $nupkgZip = Join-Path $SdkCacheDir "winsdk.zip"
        Invoke-WebRequest -Uri $SdkNugetUrl -OutFile $nupkgZip -UseBasicParsing
        Expand-Archive -Path $nupkgZip -DestinationPath $SdkCacheDir -Force
        Remove-Item $nupkgZip -Force

        $makeappx = Find-SdkTool "makeappx.exe"
        $makepri = Find-SdkTool "makepri.exe"
        $signtool = Find-SdkTool "signtool.exe"
    }

    if (-not $makeappx -or -not $makepri) {
        throw "Could not locate makeappx.exe and makepri.exe after SDK setup."
    }

    # Verify Microsoft Authenticode signature on downloaded SDK tools
    foreach ($tool in @($makeappx, $makepri)) {
        $sig = Get-AuthenticodeSignature $tool
        if ($sig.Status -ne "Valid" -or $sig.SignerCertificate.Subject -notmatch "Microsoft") {
            throw "Refusing to run untrusted SDK binary: $tool (Status=$($sig.Status))"
        }
    }

    return @{
        MakeAppx = $makeappx
        MakePri  = $makepri
        SignTool = $signtool
    }
}

# 1. Build PyInstaller --onedir bundle
if (-not $SkipPyInstaller) {
    Write-Host "==> Building Screen Guard (--onedir, no UPX)..."
    & cmd.exe /c "`"$(Join-Path $RootDir 'source\build\build.cmd')`""
    if ($LASTEXITCODE -ne 0) {
        throw "PyInstaller build failed with exit code $LASTEXITCODE"
    }
}

if (-not (Test-Path (Join-Path $DistAppDir "ScreenGuard.exe"))) {
    throw "Expected PyInstaller output not found at $DistAppDir\ScreenGuard.exe"
}

$Python = Join-Path $RootDir ".venv\Scripts\python.exe"
if (-not (Test-Path $Python)) {
    throw "Expected virtual environment Python at $Python"
}

# 2. Generate all MSIX visual assets
Write-Host "==> Generating Microsoft Store visual assets..."
& $Python (Join-Path $MsixDir "generate_assets.py") --out $AssetsDir
if ($LASTEXITCODE -ne 0) {
    throw "Asset generation failed."
}

# 3. Stage MSIX manifest & Assets first (before copying Python binaries so makepri only indexes real assets with zero PRI249 warnings)
Write-Host "==> Staging MSIX payload..."
if (Test-Path $StagingDir) {
    Remove-Item -Recurse -Force $StagingDir
}
New-Item -ItemType Directory -Force -Path (Join-Path $StagingDir "Assets") | Out-Null

Copy-Item -Path (Join-Path $AssetsDir "*.png") -Destination (Join-Path $StagingDir "Assets") -Force

# 4. Render & validate AppxManifest.xml
$manifestArgs = @(
    (Join-Path $MsixDir "render_manifest.py"),
    "--out", (Join-Path $StagingDir "AppxManifest.xml")
)
if ($IdentityName)         { $manifestArgs += @("--identity-name", $IdentityName) }
if ($Publisher)            { $manifestArgs += @("--publisher", $Publisher) }
if ($PublisherDisplayName) { $manifestArgs += @("--publisher-display-name", $PublisherDisplayName) }
if ($Version)              { $manifestArgs += @("--version", $Version) }

$metaJson = & $Python @manifestArgs
if ($LASTEXITCODE -ne 0) {
    throw "AppxManifest.xml rendering failed."
}
$meta = $metaJson | ConvertFrom-Json

# 5. Locate & verify Windows SDK tools
$sdk = Ensure-SdkTools
Write-Host "==> Using MakePri:  $($sdk.MakePri)"
Write-Host "==> Using MakeAppx: $($sdk.MakeAppx)"

# 6. Build single merged resources.pri outside staging, then move into staging
$priConfig = Join-Path $MsixDir "priconfig.xml"
$priTemp = Join-Path $MsixDir "resources.pri"
& $sdk.MakePri createconfig /cf $priConfig /dq lang-en-US_scale-100 /pv 10.0.0 /o | Out-Host
if ($LASTEXITCODE -ne 0) { throw "makepri createconfig failed ($LASTEXITCODE)" }

[xml]$priXml = Get-Content -Path $priConfig -Raw
$pkgNode = $priXml.SelectSingleNode("/resources/packaging")
if ($pkgNode) {
    [void]$pkgNode.ParentNode.RemoveChild($pkgNode)
    $priXml.Save($priConfig)
}

& $sdk.MakePri new /pr $StagingDir /cf $priConfig /mn (Join-Path $StagingDir "AppxManifest.xml") /of $priTemp /o | Out-Host
if ($LASTEXITCODE -ne 0) { throw "makepri new failed ($LASTEXITCODE)" }
Remove-Item $priConfig -Force -ErrorAction SilentlyContinue
Move-Item -Path $priTemp -Destination (Join-Path $StagingDir "resources.pri") -Force

# 7. Copy --onedir application payload into staging\ScreenGuard\
New-Item -ItemType Directory -Force -Path (Join-Path $StagingDir "ScreenGuard") | Out-Null
Copy-Item -Path (Join-Path $DistAppDir "*") -Destination (Join-Path $StagingDir "ScreenGuard") -Recurse -Force

# 8. Pack .msix
New-Item -ItemType Directory -Force -Path $OutDir | Out-Null
$msixName = "ScreenGuard_$($meta.version)_$($meta.architecture).msix"
$msixPath = Join-Path $OutDir $msixName

Write-Host "==> Packing $msixPath..."
& $sdk.MakeAppx pack /d $StagingDir /p $msixPath /o | Out-Host
if ($LASTEXITCODE -ne 0) { throw "makeappx pack failed ($LASTEXITCODE)" }

# 8. Optional self-signed dev signature for local sideload testing
if ($TestSign) {
    if (-not $sdk.SignTool) {
        throw "signtool.exe not found; cannot test-sign."
    }
    Write-Host "==> Signing MSIX with local self-signed dev certificate for $($meta.publisher)..."
    $cert = Get-ChildItem Cert:\CurrentUser\My -CodeSigningCert |
        Where-Object { $_.Subject -eq $meta.publisher -and $_.NotAfter -gt (Get-Date) } |
        Select-Object -First 1
    if (-not $cert) {
        $cert = New-SelfSignedCertificate `
            -Type Custom `
            -Subject $meta.publisher `
            -KeyUsage DigitalSignature `
            -FriendlyName "Screen Guard Local Dev Test Cert" `
            -CertStoreLocation "Cert:\CurrentUser\My" `
            -TextExtension @("2.5.29.37={text}1.3.6.1.5.5.7.3.3", "2.5.29.19={text}")
        Write-Host "Created dev test cert thumbprint: $($cert.Thumbprint)"
    }
    & $sdk.SignTool sign /fd SHA256 /sha1 $cert.Thumbprint $msixPath | Out-Host
    if ($LASTEXITCODE -ne 0) { throw "signtool failed ($LASTEXITCODE)" }
}

$hash = (Get-FileHash -Algorithm SHA256 $msixPath).Hash
$sizeMB = [math]::Round((Get-Item $msixPath).Length / 1MB, 2)

Write-Host ""
Write-Host "============================================================"
Write-Host "MSIX BUILD SUCCEEDED"
Write-Host "  Package:   $msixPath ($sizeMB MB)"
Write-Host "  Identity:  $($meta.identityName) v$($meta.version) ($($meta.architecture))"
Write-Host "  Publisher: $($meta.publisher)"
Write-Host "  SHA-256:   $hash"
if ($meta.publisher -eq "CN=ScreenGuardDev") {
    Write-Host "  NOTE: Using dev placeholder Publisher/Identity."
    Write-Host "        Update msix\msix_config.json with your Microsoft Partner Center"
    Write-Host "        Identity Name and Publisher CN before Store submission."
}
Write-Host "============================================================"
