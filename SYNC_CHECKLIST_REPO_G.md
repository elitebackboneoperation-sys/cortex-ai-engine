# Checklist Sinkronisasi Perubahan di Repo G (`G:\Projects\AgentOsso\cortex-ai-engine`)

1. Ekstrak isi ZIP ini ke folder root repo di Mini PC:
   `G:\Projects\AgentOsso\cortex-ai-engine`
2. Pastikan gambar avatar diletakkan secara manual di folder `assets/` (tidak disertakan di ZIP).
3. Verifikasi `core/guard.py` dan Kill Switch tetap aktif (`fail_closed: true`).
4. Jalankan commit Git di terminal Mini PC (`G:\Projects\AgentOsso\cortex-ai-engine`):
   ```powershell
   cd G:\Projects\AgentOsso\cortex-ai-engine
   git status
   git add CLAUDE.md agents/ config/agents_registry.yaml assets/README_AVATARS.txt SYNC_CHECKLIST_REPO_G.md
   git commit -m "docs(agents): sync 4-agent architecture (Bell, Osso, Gina, Oyyo) & separate Agent Mami"
   ```
