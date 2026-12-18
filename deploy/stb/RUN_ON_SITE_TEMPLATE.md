# Panduan Cepat - Deploy STB di Lokasi Klien (Zero-Touch)

Ganti nilai `SITE-002`, `192.168.1.50`, dan `rtsp://...` sesuai lokasi.
Jangan simpan token di file. Token diminta saat perintah dijalankan.

## 0. Daftarkan site baru di Mini PC (sekali per lokasi)

Jalankan di **PowerShell sebagai Administrator** pada Mini PC.

**a) Buat token acak 43 karakter (opsional, catat nilai yang tampil)**

```powershell
-join ((48..57)+(65..90)+(97..122) | Get-Random -Count 43 | ForEach-Object {[char]$_})
```

**b) Simpan token ke environment Machine (bukan User)**

```powershell
$Site='SITE-002'; $Name="CORTEX_INGEST_TOKEN_$Site"; $Tok=Read-Host -AsSecureString "Token $Site"; $t=[Runtime.InteropServices.Marshal]::PtrToStringBSTR([Runtime.InteropServices.Marshal]::SecureStringToBSTR($Tok)); [Environment]::SetEnvironmentVariable($Name,$t,'Machine'); "OK $Name ($($t.Length) karakter)"
```

**c) Daftarkan site di `config/endpoints.json` (tanpa ini receiver menjawab 403)**

```powershell
$p='C:\Users\Lenovo_10FL\cortex-ai-engine\config\endpoints.json'; $j=Get-Content $p -Raw | ConvertFrom-Json; $j.ingest.sites | Add-Member -NotePropertyName 'SITE-002' -NotePropertyValue ([pscustomobject]@{label='Lokasi klien 2'; token_env='CORTEX_INGEST_TOKEN_SITE_002'}) -Force; $j | ConvertTo-Json -Depth 8 | Set-Content $p -Encoding UTF8; "sites: " + ($j.ingest.sites.PSObject.Properties.Name -join ', ')
```

**d) Restart receiver dan cek port 8787**

```powershell
schtasks /end /tn "CortexCam-Autostart-IngestReceiver"; Start-Sleep 2; schtasks /run /tn "CortexCam-Autostart-IngestReceiver"; Start-Sleep 8; (Get-NetTCPConnection -LocalPort 8787 -State Listen).OwningProcess
```

**e) Ambil token untuk dibawa ke lokasi (disalin ke clipboard, tidak dicetak)**

```powershell
$t=[Environment]::GetEnvironmentVariable('CORTEX_INGEST_TOKEN_SITE_002','Machine'); Set-Clipboard $t; "Token ada di clipboard ($($t.Length) karakter)"
```

## 1. Deploy STB - satu baris (PowerShell di laptop atau Mini PC)

```powershell
cd C:\Users\Lenovo_10FL\cortex-ai-engine; .\deploy\stb\zero_touch_deploy.ps1 -StbHost 192.168.1.50 -SiteId SITE-002 -IngestToken (Read-Host "Token SITE-002") -RtspUrl "rtsp://admin:PASSWORD@192.168.1.60:554/stream1"
```

STB baru yang belum masuk tailnet:

```powershell
cd C:\Users\Lenovo_10FL\cortex-ai-engine; .\deploy\stb\zero_touch_deploy.ps1 -StbHost 192.168.1.50 -SiteId SITE-002 -IngestToken (Read-Host "Token SITE-002") -RtspUrl "rtsp://admin:PASSWORD@192.168.1.60:554/stream1" -TsAuthKey (Read-Host "Auth key Tailscale")
```

## 2. Deploy STB - satu baris (Git Bash / WSL / Linux)

```bash
cd /c/Users/Lenovo_10FL/cortex-ai-engine && CORTEX_INGEST_TOKEN="$(read -rs -p 'Token: ' t; echo "$t")" ./deploy/stb/zero_touch_deploy.sh --stb-host 192.168.1.50 --site-id SITE-002 --rtsp-url "rtsp://admin:PASSWORD@192.168.1.60:554/stream1"
```

STB baru yang belum masuk tailnet:

```bash
cd /c/Users/Lenovo_10FL/cortex-ai-engine && ./deploy/stb/zero_touch_deploy.sh --stb-host 192.168.1.50 --site-id SITE-002 --ingest-token "$(read -rs -p 'Token: ' t; echo "$t")" --rtsp-url "rtsp://admin:PASSWORD@192.168.1.60:554/stream1" --ts-authkey "$(read -rs -p 'Auth key: ' k; echo "$k")"
```

## 3. Cek hasil di Mini PC (setelah skrip selesai)

```powershell
Get-Content C:\Users\Lenovo_10FL\cortex-ai-engine\logs\ingested_events.jsonl -Tail 3
```

Baris baru harus memuat `"site_id": "SITE-002"`. Skrip juga mencetak:

- `SERVICE cortexcam-go2rtc: active (running), enabled`
- `SERVICE cortexcam-ingest: active (running), enabled`
- `RINGKASAN: n/n lulus (100%), 0 kritis gagal`
- `HASIL AKHIR: HTTP 200 OK - event uji diterima receiver Mini PC`

## 4. Checklist fisik di lokasi (5 menit)

1. STB menyala dan tersambung ke jaringan klien (kabel LAN atau Wi-Fi).
2. IP STB dapat di-ping dari laptop: `ping 192.168.1.50`.
3. SSH masuk tanpa password: `ssh root@192.168.1.50 "hostname"`.
4. Kamera terjangkau dari STB: `ssh root@192.168.1.50 "curl -s -m 5 telnet://192.168.1.60:554"` (atau cek di DVR).
5. Skrip zero-touch selesai dengan kode 0 dan `HTTP 200 OK`.
6. Tailscale STB terdaftar: `ssh root@192.168.1.50 "tailscale status | head -3"`.
7. go2rtc lokal hidup: `ssh root@192.168.1.50 "systemctl is-active cortexcam-go2rtc"`.
8. Antrean offline kosong: `ssh root@192.168.1.50 "wc -l /opt/cortexcam/app/logs/offline_queue.jsonl"`.
9. Reboot uji: `ssh root@192.168.1.50 "reboot"`, tunggu 60 detik, lalu ulangi langkah 6-8.

## 5. Jika ada error

| Kode | Arti | Perbaikan |
|---|---|---|
| `HTTP 200 OK` | Berhasil | Tidak ada |
| `HTTP 400` | `site_id` tidak terkirim | `CORTEX_SITE_ID` kosong di `/opt/cortexcam/.env` |
| `HTTP 401` | Token tidak cocok | Bandingkan token STB dengan env Machine Mini PC untuk site itu |
| `HTTP 403` | Site belum terdaftar | Jalankan langkah 0c lalu restart receiver (0d) |
| `HTTP 0` | Receiver tidak terjangkau | Cek `tailscale status`, firewall 8787, `curl http://100.108.104.80:8787` |
| `SSH ... gagal` | Tidak bisa masuk STB | Cek IP, user, kunci: `ssh-copy-id root@IP` |
| `GAGAL: install-stb.sh` | Pemasang berhenti | Lihat pesan `[install]` tepat di atasnya |

## 6. Catatan keamanan

- Skrip tidak menyimpan token, password, atau auth key di dalam file.
- Token dikirim ke STB lewat stdin, bukan argumen perintah, jadi tidak muncul di daftar proses.
- File `/opt/cortexcam/.env` ditulis atomik dengan izin `600` milik `root`.
- `TS_AUTHKEY` dipakai sekali untuk `tailscale up`. Hapus nilainya dari `.env` STB setelah node terdaftar.
- Token per site: jangan pakai token global `CORTEX_INGEST_TOKEN` untuk lokasi klien.
