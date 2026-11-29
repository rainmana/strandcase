param([Parameter(Mandatory = $true)][string]$Binary)
$ErrorActionPreference = "Stop"

if (-not [Environment]::UserInteractive -or (Get-Process -Id $PID).SessionId -eq 0) {
    Write-Host "::notice::No interactive Windows desktop session; packaged GUI check skipped."
    exit 0
}

$app = Start-Process -FilePath $Binary -PassThru
try {
    $deadline = [DateTime]::UtcNow.AddSeconds(60)
    while ([DateTime]::UtcNow -lt $deadline) {
        $app.Refresh()
        if ($app.HasExited) {
            throw "Installed executable exited before opening a window (code $($app.ExitCode))."
        }
        if ($app.MainWindowHandle -ne [IntPtr]::Zero -and $app.MainWindowTitle -eq "Strandcase") {
            Write-Host "The installed Windows app opened the Strandcase window."
            return
        }
        Start-Sleep -Milliseconds 300
    }
    throw "Timed out waiting for the installed Strandcase window."
} finally {
    if (-not $app.HasExited) {
        $null = $app.CloseMainWindow()
        if (-not $app.WaitForExit(5000)) { $app.Kill() }
    }
    $app.Dispose()
}
