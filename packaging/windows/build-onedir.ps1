param(
    [switch]$SkipUiBuild,
    [switch]$Launch,
    [string]$PythonPath = "",
    # Folder or path of ISCC.exe (Inno Setup 6.3 or newer). Without it only the program folder is built.
    [string]$InnoSetupPath = ""
)

$ErrorActionPreference = "Stop"
$repo = (Resolve-Path (Join-Path $PSScriptRoot "..\..\")).Path
$finalDist = Join-Path $repo "dist\Scoutlas"
$finalExe = Join-Path $finalDist "Scoutlas.exe"
$buildStamp = Get-Date -Format "yyyyMMdd-HHmmss"
$buildId = [guid]::NewGuid().ToString("N")
$stagingRoot = Join-Path $repo ".build\scoutlas-$buildStamp-$buildId"
$stagingWork = Join-Path $stagingRoot "work"
$stagingDist = Join-Path $stagingRoot "dist"
$backupDist = Join-Path $repo ".build\previous-Scoutlas-$buildStamp-$buildId"
$finalManifest = Join-Path $repo "dist\Scoutlas-package-manifest.json"
$stagedManifest = Join-Path $stagingRoot "Scoutlas-package-manifest.json"
$replacedOldDist = $false

function Stop-WithMessage([string]$Message) { throw $Message }

function Get-DirectorySummary([string]$Path) {
    if (-not (Test-Path -LiteralPath $Path)) {
        return [pscustomobject]@{ Bytes = 0L; Files = 0 }
    }
    $items = @(Get-ChildItem -LiteralPath $Path -File -Recurse -Force)
    $bytes = [long](($items | Measure-Object -Property Length -Sum).Sum)
    return [pscustomobject]@{ Bytes = $bytes; Files = $items.Count }
}

function Get-PackageRelativePath([string]$BasePath, [string]$FullPath) {
    $base = [IO.Path]::GetFullPath($BasePath).TrimEnd('\') + '\'
    $full = [IO.Path]::GetFullPath($FullPath)
    if (-not $full.StartsWith($base, [StringComparison]::OrdinalIgnoreCase)) {
        Stop-WithMessage ("Package file resolved outside staging: {0}" -f $full)
    }
    return $full.Substring($base.Length)
}

function Assert-PackageContent([string]$Description, [string[]]$Candidates) {
    foreach ($candidate in $Candidates) {
        if (Test-Path -LiteralPath (Join-Path $stagedPackage $candidate)) {
            return
        }
    }
    Stop-WithMessage ("Staged package is missing required runtime content: {0}." -f $Description)
}

# Do not build over a package that is still running: Windows may lock its
# binaries. Failing early is safer than silently terminating a user's app.
$running = @(Get-Process -Name "Scoutlas" -ErrorAction SilentlyContinue)
if ($running.Count -gt 0) {
    $details = $running | ForEach-Object {
        $path = $null
        try { $path = $_.Path } catch { $path = "path unavailable" }
        "PID $($_.Id) ($path)"
    }
    Stop-WithMessage ("Scoutlas.exe is currently running: {0}. Close it before building; the existing dist package was not changed." -f ($details -join ", "))
}

$version = "unknown"
$pyproject = Join-Path $repo "pyproject.toml"
if (Test-Path -LiteralPath $pyproject) {
    $versionMatch = Select-String -LiteralPath $pyproject -Pattern '^version\s*=\s*"([^"]+)"' | Select-Object -First 1
    if ($versionMatch) { $version = $versionMatch.Matches[0].Groups[1].Value }
}
if (-not (Select-String -LiteralPath (Join-Path $PSScriptRoot "version_info.txt") -SimpleMatch "'ProductVersion', '$version.0'" -Quiet)) {
    Stop-WithMessage "version_info.txt and pyproject.toml name different versions."
}

try {
    $null = New-Item -ItemType Directory -Force -Path $stagingWork, $stagingDist

    if (-not $SkipUiBuild) {
        $pnpm = Get-Command pnpm -ErrorAction Stop
        Push-Location (Join-Path $repo "ui")
        try {
            if (-not (Test-Path -LiteralPath (Join-Path (Get-Location) "node_modules\.pnpm"))) {
                & $pnpm.Source install --frozen-lockfile
                if ($LASTEXITCODE -ne 0) {
                    Stop-WithMessage "pnpm dependency install failed (exit code $LASTEXITCODE). The existing dist package was not changed."
                }
            }
            & $pnpm.Source run build
            if ($LASTEXITCODE -ne 0) {
                Stop-WithMessage "Vite UI build failed (exit code $LASTEXITCODE). The existing dist package was not changed."
            }
        } finally { Pop-Location }
    }

    if (-not (Test-Path -LiteralPath (Join-Path $repo "ui\dist\index.html"))) {
        Stop-WithMessage "ui/dist/index.html is missing; build the Vite production UI first. The existing dist package was not changed."
    }

    $pythonExe = if ($PythonPath) {
        (Resolve-Path -LiteralPath $PythonPath).Path
    } else {
        (Get-Command python -ErrorAction Stop).Source
    }

    & $pythonExe -c "import PyInstaller" 2>$null
    if ($LASTEXITCODE -ne 0) {
        Stop-WithMessage "PyInstaller is not installed in the selected build Python. Install it only for packaging; end users do not need Python or Node."
    }
    & $pythonExe -c "import webview, clr" 2>$null
    if ($LASTEXITCODE -ne 0) {
        Stop-WithMessage "pywebview and pythonnet are not installed in the selected build Python. Install the locked project dependencies before packaging; the existing dist package was not changed."
    }

    Push-Location $repo
    try {
        # Build outside dist/Scoutlas so a failed build cannot damage the last
        # known-good package.
        & $pythonExe -m PyInstaller --noconfirm --clean --distpath $stagingDist --workpath $stagingWork packaging\windows\scoutlas.spec
        if ($LASTEXITCODE -ne 0) {
            Stop-WithMessage "PyInstaller onedir build failed (exit code $LASTEXITCODE). The existing dist package was not changed."
        }
    } finally { Pop-Location }

    $stagedExe = Join-Path $stagingDist "Scoutlas\Scoutlas.exe"
    if (-not (Test-Path -LiteralPath $stagedExe)) {
        Stop-WithMessage "PyInstaller reported success but the staged Scoutlas.exe was not found. The existing dist package was not changed."
    }

    $stagedPackage = Join-Path $stagingDist "Scoutlas"
    # Third-party licence notices travel with the executable (regenerate with generate_third_party_licenses.py).
    $licenseSource = Join-Path $PSScriptRoot "THIRD_PARTY_LICENSES.txt"
    if (-not (Test-Path -LiteralPath $licenseSource)) {
        Stop-WithMessage "packaging\windows\THIRD_PARTY_LICENSES.txt is missing; run generate_third_party_licenses.py. The existing dist package was not changed."
    }
    Copy-Item -LiteralPath $licenseSource -Destination (Join-Path $stagedPackage "THIRD_PARTY_LICENSES.txt") -Force
    Copy-Item -LiteralPath (Join-Path $repo "LICENSE") -Destination (Join-Path $stagedPackage "LICENSE.txt") -Force
    # Without this file the window does not open when the zip was downloaded with a browser.
    Copy-Item -LiteralPath (Join-Path $PSScriptRoot "Scoutlas.exe.config") -Destination (Join-Path $stagedPackage "Scoutlas.exe.config") -Force
    $packageFiles = @(Get-ChildItem -LiteralPath $stagedPackage -File -Recurse -Force)
    $forbiddenSegments = @('.scoutlas', '.pnpm-store', 'node_modules', 'research', 'tmp_ws', 'imports', 'reports', 'cache', '.pytest_cache', '.agents', '.agent', '.codex')
    $forbiddenExtensions = @('.sqlite', '.backup', '.partial', '.snapshot', '.log', '.map', '.md', '.py', '.pdb', '.iss', '.ps1')
    $violations = @($packageFiles | Where-Object {
        $relative = Get-PackageRelativePath $stagedPackage $_.FullName
        $segments = @($relative -split '[\\/]' | ForEach-Object { $_.ToLowerInvariant() })
        ($segments | Where-Object { $forbiddenSegments -contains $_ }).Count -gt 0 -or
        $forbiddenExtensions -contains $_.Extension.ToLowerInvariant() -or
        $_.Name -like '*.prompt.txt' -or $_.Name -like 'CmMgr*'
    })
    if ($violations.Count -gt 0) {
        $names = ($violations | ForEach-Object { Get-PackageRelativePath $stagedPackage $_.FullName }) -join ', '
        Stop-WithMessage ("Staged package contains forbidden developer/user data: {0}. The existing dist package was not changed." -f $names)
    }
    $profileRoot = [IO.Path]::GetFullPath($env:USERPROFILE).TrimEnd('\')
    $forbiddenLiteralValues = @(
        $profileRoot,
        $profileRoot.Replace('\', '/'),
        $repo,
        $repo.Replace('\', '/')
    )
    if ($env:OneDrive) {
        $oneDriveRoot = [IO.Path]::GetFullPath($env:OneDrive).TrimEnd('\')
        $forbiddenLiteralValues += $oneDriveRoot, $oneDriveRoot.Replace('\', '/')
    }
    $forbiddenLiteralValues = @($forbiddenLiteralValues | Where-Object { $_ } | Sort-Object -Unique)
    # Latin-1 maps every byte to one character, so an ordinal text search is an exact byte search.
    $latin1 = [Text.Encoding]::GetEncoding(28591)
    $needles = @($forbiddenLiteralValues | ForEach-Object {
        $latin1.GetString([Text.Encoding]::UTF8.GetBytes($_))
        $latin1.GetString([Text.Encoding]::Unicode.GetBytes($_))
    })
    $literalViolations = @($packageFiles | Where-Object {
        $content = $latin1.GetString([IO.File]::ReadAllBytes($_.FullName))
        @($needles | Where-Object { $content.IndexOf($_, [StringComparison]::OrdinalIgnoreCase) -ge 0 }).Count -gt 0
    } | ForEach-Object { Get-PackageRelativePath $stagedPackage $_.FullName })
    if ($literalViolations.Count -gt 0) {
        Stop-WithMessage ("Staged package embeds a build-machine or development path: {0}. The existing dist package was not changed." -f (($literalViolations | Sort-Object -Unique) -join ', '))
    }
    # desktop.py imports pywebview lazily, so a successful PyInstaller build does not prove that the window bridge is in.
    & $pythonExe (Join-Path $PSScriptRoot "check_package.py") $stagedExe @forbiddenLiteralValues
    if ($LASTEXITCODE -ne 0) {
        Stop-WithMessage "The code inside Scoutlas.exe lacks the window bridge or names a path of this PC. The existing dist package was not changed."
    }
    Assert-PackageContent 'Scoutlas.exe' @('Scoutlas.exe')
    Assert-PackageContent 'LICENSE.txt' @('LICENSE.txt')
    foreach ($platform in 'win-x64', 'win-x86', 'win-arm64') {      # pywebview needs all three to open the window
        Assert-PackageContent "WebView2 loader $platform" @("_internal\webview\lib\runtimes\$platform\native\WebView2Loader.dll")
    }
    Assert-PackageContent 'Scoutlas.exe.config' @('Scoutlas.exe.config')
    Assert-PackageContent 'THIRD_PARTY_LICENSES.txt' @('THIRD_PARTY_LICENSES.txt')
    Assert-PackageContent 'ui-dist\index.html' @('ui-dist\index.html', '_internal\ui-dist\index.html')
    Assert-PackageContent 'schemas\fc26_structural.json' @('schemas\fc26_structural.json', '_internal\schemas\fc26_structural.json')
    Assert-PackageContent 'schemas\fc26_fields.json' @('schemas\fc26_fields.json', '_internal\schemas\fc26_fields.json')
    # Player names are read from the user's own game; no EA database may ship with Scoutlas.
    $gameData = @($packageFiles | Where-Object { $_.Name -match 'reference_fc27|career_identity|star_baseline|\.cas$|\.db(\.gz)?$' })
    if ($gameData.Count -gt 0) {
        Stop-WithMessage ("Staged package contains game data: {0}." -f (($gameData | ForEach-Object { Get-PackageRelativePath $stagedPackage $_.FullName }) -join ', '))
    }
    $packageSummary = Get-DirectorySummary $stagedPackage
    # WebView2 itself remains an OS-provided Evergreen runtime; the native WinForms bridge
    # (pywebview + pythonnet + clr_loader/CFFI) ships with the package. Keep a bounded ceiling.
    if ($packageSummary.Bytes -gt 64MB) {
        Stop-WithMessage ("Staged package is {0:N2} MB, above the 64 MB clean-runtime safety ceiling." -f ($packageSummary.Bytes / 1MB))
    }
    $manifestFiles = @($packageFiles | ForEach-Object {
        [pscustomobject]@{
            path = (Get-PackageRelativePath $stagedPackage $_.FullName).Replace('\', '/')
            size_bytes = [long]$_.Length
            sha256 = (Get-FileHash -LiteralPath $_.FullName -Algorithm SHA256).Hash.ToLowerInvariant()
        }
    })
    [pscustomobject]@{
        product = 'Scoutlas'
        version = $version
        package_size_bytes = $packageSummary.Bytes
        package_file_count = $packageSummary.Files
        pywebview_archive_check = 'passed'
        forbidden_content_check = 'passed'
        forbidden_path_literal_check = 'passed'
        files = $manifestFiles
    } | ConvertTo-Json -Depth 5 | Set-Content -LiteralPath $stagedManifest -Encoding UTF8

    $null = New-Item -ItemType Directory -Force -Path (Split-Path -Parent $finalDist)
    if (Test-Path -LiteralPath $finalDist) {
        Move-Item -LiteralPath $finalDist -Destination $backupDist
        $replacedOldDist = $true
    }

    try {
        Move-Item -LiteralPath (Join-Path $stagingDist "Scoutlas") -Destination $finalDist
        Move-Item -LiteralPath $stagedManifest -Destination $finalManifest -Force
    } catch {
        if ($replacedOldDist -and (Test-Path -LiteralPath $backupDist) -and -not (Test-Path -LiteralPath $finalDist)) {
            Move-Item -LiteralPath $backupDist -Destination $finalDist
            $replacedOldDist = $false
        }
        throw
    }

    if ($replacedOldDist -and (Test-Path -LiteralPath $backupDist)) {
        Remove-Item -LiteralPath $backupDist -Recurse -Force
        $replacedOldDist = $false
    }

    $builtAt = Get-Date
    $finalPackageSummary = Get-DirectorySummary $finalDist
    Write-Host "Scoutlas onedir build succeeded."
    Write-Host ("Version: {0}" -f $version)
    Write-Host ("Build timestamp: {0}" -f $builtAt.ToString("yyyy-MM-dd HH:mm:ss zzz"))
    Write-Host ("Executable: {0}" -f $finalExe)
    Write-Host ("Package manifest: {0}" -f $finalManifest)
    Write-Host ("Installation package: {0:N2} MB ({1} files)" -f ($finalPackageSummary.Bytes / 1MB), $finalPackageSummary.Files)

    if ($InnoSetupPath) {
        $iscc = if (Test-Path -LiteralPath $InnoSetupPath -PathType Container) { Join-Path $InnoSetupPath "ISCC.exe" } else { $InnoSetupPath }
        $setupExe = Join-Path $repo "dist\Scoutlas-Setup-$version.exe"
        & $iscc /Qp "/DAppVersion=$version" "/DSourceDir=$finalDist" "/DOutputDir=$(Split-Path -Parent $setupExe)" (Join-Path $PSScriptRoot "scoutlas.iss")
        if ($LASTEXITCODE -ne 0) { Stop-WithMessage "Inno Setup failed (exit code $LASTEXITCODE)." }
        $setupHash = (Get-FileHash -LiteralPath $setupExe -Algorithm SHA256).Hash.ToLowerInvariant()
        Set-Content -LiteralPath "$setupExe.sha256" -Value "$setupHash  $(Split-Path -Leaf $setupExe)" -Encoding ascii
        Write-Host ("Installer: {0} ({1:N2} MB), SHA-256 {2}" -f $setupExe, ((Get-Item -LiteralPath $setupExe).Length / 1MB), $setupHash)
    }

    if ($Launch) {
        Start-Process -FilePath $finalExe -WorkingDirectory $finalDist
        Write-Host "Launched the newly built Scoutlas.exe."
    }
} finally {
    if ($replacedOldDist -and (Test-Path -LiteralPath $backupDist) -and -not (Test-Path -LiteralPath $finalDist)) {
        Move-Item -LiteralPath $backupDist -Destination $finalDist
    }
    if (Test-Path -LiteralPath $stagingRoot) {
        Remove-Item -LiteralPath $stagingRoot -Recurse -Force -ErrorAction SilentlyContinue
    }
}
