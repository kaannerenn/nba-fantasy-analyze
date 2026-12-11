# nbafa gunluk gorevini Windows Gorev Zamanlayici'ya kaydeder (her gun 09:15, yerel saat).
# Calistirma:  powershell -ExecutionPolicy Bypass -File scripts\register_task.ps1
param(
    [string]$TaskName = "nbafa-gunluk",
    [string]$At = "09:15"
)

$repo = Split-Path -Parent $PSScriptRoot
$cmd  = Join-Path $repo "scripts\daily.cmd"

$action   = New-ScheduledTaskAction -Execute "cmd.exe" -Argument "/c `"$cmd`"" -WorkingDirectory $repo
$trigger  = New-ScheduledTaskTrigger -Daily -At $At
# StartWhenAvailable: bilgisayar 09:15'te kapali/uykudaysa acilinca calistir.
$settings = New-ScheduledTaskSettingsSet -StartWhenAvailable -AllowStartIfOnBatteries `
            -DontStopIfGoingOnBatteries -ExecutionTimeLimit (New-TimeSpan -Minutes 30) `
            -RestartCount 2 -RestartInterval (New-TimeSpan -Minutes 10)

Register-ScheduledTask -TaskName $TaskName -Action $action -Trigger $trigger -Settings $settings `
    -Description "nbafa: NBA istatistikleri + Yahoo kadro anlik goruntusu + saglik kontrolu" -Force

Write-Host "Kaydedildi: $TaskName (her gun $At). Hemen denemek icin: Start-ScheduledTask -TaskName $TaskName"
