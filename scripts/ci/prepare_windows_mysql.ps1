# Prepare a separate Oracle MySQL 8.4 prerequisite for the x64 Windows smoke.
# The administrative image stays in the runner's temporary directory. It is never
# part of the Strandcase installer and no machine-wide MySQL service is installed.
[CmdletBinding()]
param([string] $WorkDirectory = $env:RUNNER_TEMP)

$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'
if (!$WorkDirectory) { $WorkDirectory = [System.IO.Path]::GetTempPath() }
$version = '8.4.9'
$msi = "mysql-$version-winx64.msi"
# Microsoft WinGet's reviewed hash for Oracle's x64 MSI:
# https://github.com/microsoft/winget-pkgs/blob/c911124112b1406028e7d811f4c421ddf9ad9c29/manifests/o/Oracle/MySQL/8.4.9/Oracle.MySQL.installer.yaml
$sha256 = '7C3CAEDE97BB4AF923505A92E0B9C9FAB1E5074A841B632387AF7FB059AFBD1E'
$work = Join-Path $WorkDirectory ("strandcase-mysql-" + [guid]::NewGuid().ToString('N'))
$null = New-Item -ItemType Directory -Path $work
$installer = Join-Path $work $msi
$image = Join-Path $work 'administrative-image'
$null = New-Item -ItemType Directory -Path $image
try {
    # The archive location remains usable after a newer LTS patch replaces the
    # file on the release CDN. Both locations must deliver the identical MSI.
    try {
        Invoke-WebRequest -UseBasicParsing -Uri "https://cdn.mysql.com/Downloads/MySQL-8.4/$msi" -OutFile $installer
    } catch {
        Invoke-WebRequest -UseBasicParsing -Uri "https://cdn.mysql.com/archives/mysql-8.4/$msi" -OutFile $installer
    }
    if ((Get-FileHash -Algorithm SHA256 -LiteralPath $installer).Hash -ne $sha256) {
        throw "Oracle MySQL $version MSI failed its SHA-256 check."
    }
    $argsLine = "/a `"$installer`" /qn /norestart TARGETDIR=`"$image`""
    $unpack = Start-Process -FilePath (Join-Path $env:SystemRoot 'System32/msiexec.exe') -ArgumentList $argsLine -Wait -PassThru
    if ($unpack.ExitCode -ne 0) {
        throw "Windows Installer could not unpack the MySQL administrative image (exit $($unpack.ExitCode))."
    }
    $servers = @(Get-ChildItem -LiteralPath $image -File -Recurse -Filter 'mysqld.exe')
    if ($servers.Count -ne 1) { throw 'Expected one MySQL server in the verified MSI.' }
    $server = $servers[0]
    $client = Join-Path $server.Directory.FullName 'mysql.exe'
    $mysqlHome = $server.Directory.Parent.FullName
    foreach ($binary in @($server.FullName, $client)) {
        $banner = & $binary --no-defaults --version
        if ($LASTEXITCODE -ne 0 -or (($banner -join ' ') -notmatch '\bVer\s+8\.4\.9\b')) {
            throw "MySQL program did not report the pinned version. Check that the x64 Microsoft Visual C++ runtime is installed."
        }
    }
    $env:STRANDCASE_MYSQL_HOME = $mysqlHome
    if ($env:GITHUB_ENV) {
        "STRANDCASE_MYSQL_HOME=$mysqlHome" | Out-File -FilePath $env:GITHUB_ENV -Encoding utf8 -Append
    }
    Write-Host "Verified separate Oracle MySQL $version x64 prerequisite at $mysqlHome"
} finally {
    if (Test-Path -LiteralPath $installer) { Remove-Item -LiteralPath $installer -Force }
}
