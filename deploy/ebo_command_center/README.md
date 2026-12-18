# EBO Command Center (Dashboard Smart TV)

Halaman statis ringan (Nginx alpine) untuk STB Armbian 192.168.1.130.

## Deploy di STB

1. Salin folder `deploy/ebo_command_center/` ke STB, mis. `/root/ebo-command-center/`.
2. (Opsional) Taruh gambar hologram di `icons/agent-osso-holo.png`.
3. `cd /root/ebo-command-center && docker compose up -d`
4. Buka di browser TV: http://192.168.1.130:8091 (atau via Tailscale Serve bila perlu).

## Konfigurasi TV -> Bridge

- URL bridge default di `app.js`: `http://192.168.1.124:8100`.
- Override sementara via query: `http://192.168.1.130:8091/?bridge=http://100.108.104.80:8100`
  (tersimpan di localStorage browser TV).

## Catatan

- Tidak mengubah go2rtc.yaml, Portainer, Pi-hole, Uptime Kuma.
- Port 8091 dipakai; pastikan tidak bentrok dengan layanan lain.
- Backup sebelum deploy: simpan docker-compose / config STB yang ada.
- Audio TV memerlukan satu klik "Aktifkan Suara TV" untuk mengizinkan autoplay.
- YouTube/Stremio membuka tab baru; sesuaikan URL di index.html bila perlu.
