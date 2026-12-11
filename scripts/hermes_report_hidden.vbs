' Jalankan laporan Hermes tanpa jendela. Argumen: morning_report atau night_recap.
Set sh = CreateObject("WScript.Shell")
kind = "morning_report"
If WScript.Arguments.Count > 0 Then kind = WScript.Arguments(0)
root = "C:\Users\Lenovo_10FL\cortex-ai-engine"
pyw = "C:\Users\Lenovo_10FL\AppData\Local\Programs\Python\Python315\pythonw.exe"
cmd = "powershell.exe -NoProfile -WindowStyle Hidden -ExecutionPolicy Bypass -File """ & root & "\scripts\Run-HermesReport.ps1"" -Repo """ & root & """ -Kind " & kind & " -Python """ & pyw & """"
sh.Run cmd, 0, False
