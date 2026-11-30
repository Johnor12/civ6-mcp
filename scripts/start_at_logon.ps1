# Run by the "civ6 services" shortcut in the Startup folder when the user
# signs in (install_startup.ps1 creates it). Waits until Slack is reachable,
# then runs start.py: the Wi-Fi comes up some time after sign-in, the Slack
# bot exits when it cannot reach Slack, and start.py then stops the rest.

Set-Location $PSScriptRoot

function Test-Slack {
    $client = New-Object Net.Sockets.TcpClient
    try {
        $client.Connect('slack.com', 443)
        return $true
    } catch {
        return $false
    } finally {
        $client.Close()
    }
}

$waiting = $false
while (-not (Test-Slack)) {
    if (-not $waiting) {
        Write-Host 'Waiting for the network before starting the civ6 services...'
        $waiting = $true
    }
    Start-Sleep -Seconds 5
}

uv run .\start.py
