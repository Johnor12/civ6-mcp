# Creates (or rewrites) the "civ6 services" shortcut in the current user's
# Startup folder, so the services start in a Windows Terminal tab at sign-in:
#
#     powershell -ExecutionPolicy Bypass -File scripts\install_startup.ps1
#
# Delete the shortcut to undo it (Win+R, shell:startup).

$launcher = Join-Path $PSScriptRoot 'start_at_logon.ps1'
$path = Join-Path ([Environment]::GetFolderPath('Startup')) 'civ6 services.lnk'

$shortcut = (New-Object -ComObject WScript.Shell).CreateShortcut($path)
$shortcut.TargetPath = (Get-Command wt.exe -ErrorAction Stop).Source
$shortcut.Arguments = "-w 0 new-tab --title `"civ6 services`" -d `"$PSScriptRoot`" powershell.exe -NoExit -ExecutionPolicy Bypass -File `"$launcher`""
$shortcut.WorkingDirectory = $PSScriptRoot
$shortcut.Description = 'Civ 6 hotseat services: turn logger, announcer, report, out of office, Slack bot'
$shortcut.Save()

Write-Host "Created $path"
