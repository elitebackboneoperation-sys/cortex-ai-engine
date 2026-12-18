$desktop = [Environment]::GetFolderPath('Desktop')
$lnkPath = Join-Path $desktop 'Freebuff.lnk'
$shell = New-Object -ComObject WScript.Shell
$sc = $shell.CreateShortcut($lnkPath)
$sc.TargetPath = "$env:ComSpec"
$sc.Arguments = '/k title Freebuff && cd /d "C:\Users\Lenovo_10FL\cortex-ai-engine" && freebuff'
$sc.WorkingDirectory = 'C:\Users\Lenovo_10FL\cortex-ai-engine'
$sc.Description = 'Buka Freebuff CLI di folder cortex-ai-engine'
$sc.IconLocation = "$env:ComSpec,0"
$sc.Save()
Write-Output "Shortcut dibuat: $lnkPath"
