# Test the installed programs under Windows Defender Firewall. Rules live only for
# this disposable runner exercise and use the exact paths of its private copies.
function Add-WorkspaceFirewallRules([string]$Binary, [string]$Group) {
    if ($env:GITHUB_ACTIONS -ne 'true' -or -not $env:RUNNER_TEMP -or -not $env:STRANDCASE_MYSQL_HOME) {
        throw 'Firewall acceptance requires the private CI installation and MySQL prerequisite.'
    }
    $root = (Resolve-Path -LiteralPath $env:RUNNER_TEMP).Path.TrimEnd('\') + '\'
    $runtime = Join-Path (Split-Path -Parent $Binary) 'workspace'
    $node = Join-Path $runtime 'node.exe'
    $paths = @($Binary, $node, (Join-Path $runtime 'foundry.exe'), (Join-Path $runtime 'versitygw.exe'),
        (Join-Path $runtime 'strandcase-title-agent.exe'), (Join-Path $env:STRANDCASE_MYSQL_HOME 'bin/mysql.exe'),
        (Join-Path $env:STRANDCASE_MYSQL_HOME 'bin/mysqld.exe'))
    # 127.0.0.0/8 and ::1 remain available. Unspecified addresses are not remote destinations.
    $remote = @('0.0.0.1-126.255.255.255', '128.0.0.0/1', '::2-ffff:ffff:ffff:ffff:ffff:ffff:ffff:ffff')
    foreach ($path in $paths) {
        $program = (Resolve-Path -LiteralPath $path).Path
        if (-not $program.StartsWith($root, [StringComparison]::OrdinalIgnoreCase)) {
            throw 'Refusing to alter firewall policy for an executable outside the temporary runner installation.'
        }
        $name = "$Group-$([IO.Path]::GetFileName($program))"
        $created = New-NetFirewallRule -PolicyStore PersistentStore -Name $name -DisplayName $name -Group $Group `
            -Enabled True -Profile Any -Direction Outbound -Action Block -Program $program -RemoteAddress $remote
        $active = Get-NetFirewallRule -PolicyStore ActiveStore -Name $name -ErrorAction Stop
        $appFilter = $active | Get-NetFirewallApplicationFilter
        # Windows may normalize address ranges when it stores them. Compare the
        # effective rule with the normalized rule we just created.
        $expected = @(($created | Get-NetFirewallAddressFilter).RemoteAddress)
        $addresses = @(($active | Get-NetFirewallAddressFilter).RemoteAddress)
        if ($active.Enabled -ne 'True' -or $active.Profile -ne $created.Profile -or
            $active.Direction -ne 'Outbound' -or $active.Action -ne 'Block' -or
            [Environment]::ExpandEnvironmentVariables($appFilter.Program) -ne $program -or
            -not $addresses.Count -or 'Any' -in $addresses -or (Compare-Object $expected $addresses)) {
            throw "The active firewall filters differ for $([IO.Path]::GetFileName($program))."
        }
    }

    # TEST-NET-1 is reserved for documentation. Send no application data and do no DNS lookup.
    $canary = @'
const socket = require("node:net").connect(443, "192.0.2.1");
const stop = setTimeout(() => process.exit(2), 4000);
socket.once("connect", () => process.exit(3));
socket.once("error", e => {
    clearTimeout(stop);
    if (["EACCES","EPERM"].includes(e.code)) process.exit(0);
    console.error("Unexpected socket error:", e.code);
    process.exit(4);
});
'@
    & $node -e $canary
    if ($LASTEXITCODE -ne 0) { throw "The bundled Node socket did not receive an explicit firewall denial (check $LASTEXITCODE)." }
    Write-Host "Verified active IPv4/IPv6 outbound rules for seven private programs and IPv4 socket access denial."
}

function Remove-WorkspaceFirewallRules([string]$Group) {
    $rules = @(Get-NetFirewallRule -PolicyStore PersistentStore -Group $Group -ErrorAction SilentlyContinue)
    foreach ($rule in $rules) { Remove-NetFirewallRule -PolicyStore PersistentStore -Name $rule.Name -ErrorAction Stop }
    if (@(Get-NetFirewallRule -PolicyStore PersistentStore -Group $Group -ErrorAction SilentlyContinue).Count) {
        throw 'Temporary workspace firewall rules were not removed.'
    }
}

function Test-WebViewConnections($Tracked) {
    # The system WebView2 executable is shared with other applications. Inspect only
    # TCP connections owned by this app's WebView2 child PIDs at this checkpoint.
    $webview = @($Tracked | Where-Object Name -eq 'msedgewebview2.exe')
    if (-not $webview.Count) { throw 'The installed Foundry window has no tracked WebView2 processes.' }
    $connections = Get-NetTCPConnection -ErrorAction Stop | Where-Object {
        $_.OwningProcess -in $webview.ProcessId -and $_.State -notin @('Listen', 'Bound')
    }
    foreach ($connection in $connections) {
        $remote = [Net.IPAddress]::Parse($connection.RemoteAddress)
        if ($remote.IsIPv4MappedToIPv6) { $remote = $remote.MapToIPv4() }
        if (-not [Net.IPAddress]::IsLoopback($remote)) {
            throw "A tracked WebView2 process has a non-loopback TCP connection on remote port $($connection.RemotePort)."
        }
    }
    Write-Host "WebView2 child TCP snapshot contained no non-loopback connections."
}
