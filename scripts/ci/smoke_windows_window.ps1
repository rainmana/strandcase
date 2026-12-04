param(
    [Parameter(Mandatory = $true)][string]$Binary,
    [string]$S3Check
)
$ErrorActionPreference = "Stop"
$Binary = (Resolve-Path -LiteralPath $Binary).Path
$exeName = [IO.Path]::GetFileNameWithoutExtension($Binary)
$ports = @(3000, 8081, 13306, 15061, 16969, 16970, 18083, 18333)

function Get-InstalledProcesses {
    Get-Process -Name $exeName -ErrorAction SilentlyContinue | Where-Object { $_.Path -eq $Binary }
}

function Get-WorkspaceListeners {
    [Net.NetworkInformation.IPGlobalProperties]::GetIPGlobalProperties().GetActiveTcpListeners() |
        Where-Object { $_.Port -in $ports }
}

function Find-InstalledShortcut {
    $shell = New-Object -ComObject WScript.Shell
    try {
        foreach ($folder in 'Programs', 'CommonPrograms') {
            $path = [Environment]::GetFolderPath([Environment+SpecialFolder]$folder)
            if (-not $path -or -not (Test-Path -LiteralPath $path)) { continue }
            foreach ($link in Get-ChildItem -LiteralPath $path -Filter 'Strandcase.lnk' -File -Recurse) {
                $entry = $shell.CreateShortcut($link.FullName)
                if ($entry.TargetPath -eq $Binary -and -not $entry.Arguments) { return $link.FullName }
            }
        }
    } finally { $null = [Runtime.InteropServices.Marshal]::ReleaseComObject($shell) }
    throw "NSIS did not install a no-argument Start menu shortcut to the tested executable."
}

function Get-ProcessTable {
    Get-CimInstance -ClassName Win32_Process -Property Name, ProcessId, ParentProcessId, CreationDate
}

function Get-OwnedProcesses([int]$Root) {
    # CIM reads process metadata without opening restricted WebView2 children for
    # termination. Keep creation times so Windows PID reuse cannot mask a leak.
    $table = @(Get-ProcessTable)
    $pending = [Collections.Generic.Queue[int]]::new()
    $seen = [Collections.Generic.HashSet[int]]::new()
    $pending.Enqueue($Root)
    while ($pending.Count) {
        $id = $pending.Dequeue()
        if (-not $seen.Add($id)) { continue }
        $parent = $table.Where({ $_.ProcessId -eq $id }, 'First')
        if (-not $parent.Count) { continue }
        $parent[0]
        foreach ($child in $table.Where({ $_.ParentProcessId -eq $id -and $_.CreationDate -ge $parent[0].CreationDate })) {
            $pending.Enqueue($child.ProcessId)
        }
    }
}

function Get-Survivors($Tracked) {
    $current = @{}
    foreach ($p in Get-ProcessTable) { $current[$p.ProcessId] = $p.CreationDate }
    $Tracked | Where-Object { $current[$_.ProcessId] -eq $_.CreationDate }
}

function Assert-PrivateAccess([string]$Path) {
    $acl = Get-Acl -LiteralPath $Path
    $sidType = [Security.Principal.SecurityIdentifier]
    $caller = [Security.Principal.WindowsIdentity]::GetCurrent().User.Value
    $allows = @($acl.GetAccessRules($true, $true, $sidType) | Where-Object AccessControlType -eq Allow |
        ForEach-Object { $_.IdentityReference.Value })
    if ($caller -notin $allows -or @($allows | Where-Object { $_ -notin @($caller, 'S-1-5-18') }).Count) {
        throw "Workspace or owner credential grants unexpected access."
    }
}

function Get-StartupSummary([string]$Workspace) {
    $stages = @(foreach ($name in 'mysql-init', 'mysql', 'mysql-check', 'graph', 'storage', 'foundry', 'site') {
        $log = Join-Path $Workspace "logs/$name.log"
        if (Test-Path -LiteralPath $log) { $name }
    })
    $tokenExists = Test-Path -LiteralPath "$Workspace\secrets\site-token"
    return "Owner file present: $tokenExists. Service logs created: $($stages -join ', ')."
}

function Wait-FoundryWindow([string]$Shortcut, [string]$Workspace) {
    $info = [Diagnostics.ProcessStartInfo]::new()
    $info.UseShellExecute = $true
    $info.FileName = $Shortcut
    $launched = [Diagnostics.Process]::Start($info)
    try {
        $deadline = [DateTime]::UtcNow.AddSeconds(180)
        while ([DateTime]::UtcNow -lt $deadline) {
            foreach ($p in Get-InstalledProcesses) {
                if ($p.MainWindowHandle -ne [IntPtr]::Zero -and $p.MainWindowTitle -like '*Foundry*' -and
                    (Test-Path -LiteralPath "$Workspace\secrets\site-token")) {
                    $null = $p.Handle  # Retain this app instance so ExitCode remains available after WM_CLOSE.
                    return $p
                }
            }
            if ($launched -and $launched.HasExited) {
                throw "Shortcut process exited before its Foundry window was ready (code $($launched.ExitCode)). $(Get-StartupSummary $Workspace)"
            }
            Start-Sleep -Milliseconds 300
        }
        throw "The installed shortcut did not open its Foundry window and private workspace within 180 seconds. $(Get-StartupSummary $Workspace)"
    } finally {
        if ($launched) { $launched.Dispose() }
    }
}

function Stop-Workspace($App, $Tracked, [bool]$Crash) {
    if ($Crash) {
        Write-Host "Terminating only the installed app to check Windows Job Object cleanup."
        $App.Kill()
    } else {
        if (-not $App.CloseMainWindow()) { throw "The installed app did not accept WM_CLOSE." }
    }
    $deadline = [DateTime]::UtcNow.AddSeconds(75)
    do {
        $survivors = @(Get-Survivors $Tracked)
        if (-not $survivors.Count) { break }
        Start-Sleep -Milliseconds 300
    } while ([DateTime]::UtcNow -lt $deadline)
    if ($survivors.Count) { throw "Workspace processes survived shutdown: $($survivors.Name -join ', ')." }
    $App.Refresh()
    if (-not $App.HasExited -or (-not $Crash -and $App.ExitCode -ne 0)) {
        throw "The installed app failed to exit normally."
    }
    if (@(Get-WorkspaceListeners).Count) { throw "A workspace listener survived app shutdown." }
}

if (@(Get-InstalledProcesses).Count -or @(Get-WorkspaceListeners).Count) {
    throw "The tested app or a required workspace port is already in use."
}
$shortcut = Find-InstalledShortcut
$temp = Join-Path ([IO.Path]::GetTempPath()) ("sc-" + [guid]::NewGuid().ToString("N").Substring(0, 12))
$null = New-Item -ItemType Directory -Path $temp
$oldData = $env:XDG_DATA_HOME
$oldWebViewData = $env:WEBVIEW2_USER_DATA_FOLDER
$workspace = Join-Path $temp "strandcase\workspace"
$record = Join-Path $temp "fixture.json"
$finished = $false
$firewallGroup = $null
try {
    if ($env:GITHUB_ACTIONS -eq 'true') {
        . "$PSScriptRoot/windows_workspace_network.ps1"
        $firewallGroup = 'Strandcase-CI-' + [guid]::NewGuid().ToString('N')
        Add-WorkspaceFirewallRules $Binary $firewallGroup
    }
    $env:XDG_DATA_HOME = $temp
    $env:WEBVIEW2_USER_DATA_FOLDER = Join-Path $temp 'webview'
    foreach ($step in 'create', 'before-crash', 'after-crash') {
        Write-Host "Opening the installed Start menu shortcut ($step)."
        $app = $null
        $tracked = @()
        try {
            $app = Wait-FoundryWindow $shortcut $workspace
            Assert-PrivateAccess $workspace
            Assert-PrivateAccess "$workspace\secrets\site-token"
            $mode = if ($step -eq 'create') { 'create' } else { 'verify' }
            & python -u "$PSScriptRoot/smoke_windows_workspace.py" $mode $workspace $record
            if ($LASTEXITCODE -ne 0) { throw "The $step API acceptance failed." }
            if ($step -eq 'create' -and $S3Check) {
                & $S3Check "$workspace\secrets\s3-secret"
                if ($LASTEXITCODE -ne 0) { throw "The multipart and range S3 check failed." }
            }
            $tracked = @(Get-OwnedProcesses $app.Id)
            if ($firewallGroup) { Test-WebViewConnections $tracked }
            $names = @($tracked | ForEach-Object { [IO.Path]::GetFileNameWithoutExtension($_.Name) })
            foreach ($name in 'foundry', 'mysqld', 'versitygw', 'node') {
                if ($name -notin $names) { throw "The installed window does not supervise $name." }
            }
            $listeners = @(Get-WorkspaceListeners)
            foreach ($port in $ports) {
                if ($port -notin $listeners.Port) { throw "Expected workspace listener $port is missing." }
            }
            if (@($listeners | Where-Object { -not [Net.IPAddress]::IsLoopback($_.Address) }).Count) {
                throw "A workspace service is listening outside loopback."
            }
            Stop-Workspace $app $tracked ($step -eq 'before-crash')
        } finally {
            # Only clean up this installation; a previous app and occupied ports were rejected above.
            foreach ($p in @(Get-InstalledProcesses)) {
                if (-not $p.HasExited) { $p.Kill() }
                $p.Dispose()
            }
            if ($tracked.Count) {
                foreach ($p in Get-Survivors $tracked) { Stop-Process -Id $p.ProcessId -Force -ErrorAction SilentlyContinue }
            }
            if ($app) { $app.Dispose() }
        }
    }
    $finished = $true
    Write-Host "Verified three shortcut launches, private owner and original document bytes, durable graph, normal quit and crash recovery."
} finally {
    $env:XDG_DATA_HOME = $oldData
    $env:WEBVIEW2_USER_DATA_FOLDER = $oldWebViewData
    try {
        if ($firewallGroup) { Remove-WorkspaceFirewallRules $firewallGroup }
    } finally {
        try { Remove-Item -LiteralPath $temp -Recurse -Force }
        catch {
            if ($finished) { throw "The disposable workspace remained locked after shutdown." }
            Write-Warning "The failed run could not remove its disposable workspace."
        }
    }
}
