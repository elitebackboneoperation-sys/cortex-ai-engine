# Aturan Memori Proyek (Obsidian Vault)

Vault memori CortexCam/Oyyo: `C:\Users\Lenovo_10FL\Obsidian\CortexCam-Memory`

## Kapan Wajib Update

Setiap commit baru atau perubahan besar (fitur, perbaikan, konfigurasi, task, arsitektur):

1. `02-Changelog.md` — tambahkan entri baru di paling atas:
   `### <hash> — <judul>`, `Waktu`, `File`, `Isi`, `Validasi`, `Belum diuji`.
2. `00-Index.md` — perbarui **Commit Terakhir**, **Arsitektur Saat Ini**, dan **Status Task Scheduler** bila berubah.
3. `01-Keputusan-Teknis.md` — tambahkan aturan baru yang tidak boleh dilanggar.
4. `03-Todo-dan-Uji.md` — tandai item uji selesai/tambah item baru.
5. Perbarui `terakhir_diperbarui` di YAML frontmatter file yang diubah.

## Format

- Markdown `.md` + YAML frontmatter (`tags`, `tanggal_dibuat`, `terakhir_diperbarui`, `status`).
- Wiki-link Obsidian: `[[02-Changelog]]` (tanpa `.md`).
- Bahasa Indonesia, singkat.

## Larangan

- Jangan simpan token, password, API key, isi kunci privat, atau token ingest ke vault.
- Jangan tempel isi `config/owner_password.json` atau nilai env rahasia.
- Jangan hapus entri changelog lama.

Aturan lengkap ada di vault: `04-Aturan-Pemeliharaan.md`.
