// Dijalankan sebelum halaman digambar, supaya tema tidak berkedip.
try { document.documentElement.dataset.theme = localStorage.getItem("cortex-theme") === "light" ? "light" : "dark"; } catch {}
