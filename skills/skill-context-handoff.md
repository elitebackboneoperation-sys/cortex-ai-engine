# Skill: Serah-Terima Konteks (Failover)
- Sebelum pindah model, baca `core.context_store.context_snapshot(limit=5)`.
- Kirim ringkasan konteks ke model baru. Jangan mengarang riwayat yang tidak ada di store.
- Setelah giliran selesai, tulis `record_turn` dengan `agent`, `tier`, `skill`, `status`, dan `summary`.
- Rahasia tidak masuk konteks. Kunci seperti `password` atau `token` otomatis menjadi `***`.
- Kalau store penuh (`CONTEXT_FULL`), berhenti dan laporkan. Jangan menghapus riwayat.
