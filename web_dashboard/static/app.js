const $ = (s, el = document) => el.querySelector(s);
const esc = v => String(v ?? "").replace(/[&<>"']/g, c => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c]));
const icon = n => `<i data-lucide="${n}"></i>`;
const icons = () => window.lucide && lucide.createIcons();
let S = null, shotV = Date.now(), clipCam = "", editing = null;
const store = {
  get(k) { try { return localStorage.getItem(k); } catch { return null; } },
  set(k, v) { try { localStorage.setItem(k, v); } catch {} },
};
let lang = store.get("cortex-lang") === "en" ? "en" : "id";
const t = (id, en) => lang === "en" ? en : id;
const tx = v => v && typeof v === "object" ? (v[lang] ?? v.id) : v;

const PAGES = {
  dashboard: () => ["Dashboard", t("Ringkasan kondisi CCTV Anda saat ini.", "An overview of your CCTV right now.")],
  live: () => [t("Kamera Langsung", "Live Views"), t("Gambar terbaru dari semua kamera. Klik gambar untuk memperbesar.", "The latest image from every camera. Click an image to enlarge it.")],
  rekaman: () => [t("Minta Rekaman", "Request Footage"), t("Pilih kamera, tanggal, dan jam kejadian. Klip akan dipotong otomatis.", "Pick the camera, date and time. The clip is cut automatically.")],
  staff: () => [t("Akses Staf", "Staff Access"), t("Atur siapa yang boleh melihat CCTV lewat Telegram, dan kamera mana saja.", "Control who can view the CCTV on Telegram, and which cameras.")],
  storage: () => [t("Penyimpanan", "Storage & Disk"), t("Sisa ruang untuk menyimpan rekaman.", "Space left for recordings.")],
  status: () => [t("Status Sistem", "System Status"), t("Kesehatan kamera dan sistem, plus riwayat kejadian.", "Camera and system health, plus event history.")],
  settings: () => [t("Pengaturan", "Settings"), t("Tampilan, notifikasi, agent Oyyo, dan sesi login.", "Appearance, alerts, the Oyyo agent and your session.")],
};

async function api(path, method = "GET", data) {
  let res;
  try {
    res = await fetch("/api/" + path, {method, headers: {"X-Oyyo": "1", "X-Lang": lang, "Content-Type": "application/json"},
      body: data === undefined ? undefined : JSON.stringify(data)});
  } catch { throw new Error(t("Tidak bisa terhubung ke server dashboard.", "Can't reach the dashboard server.")); }
  const out = await res.json().catch(() => ({}));
  if (res.status === 401 && path !== "login") { showLogin(); }
  if (!res.ok) throw new Error(out.error || t("Permintaan gagal", "Request failed") + " (" + res.status + ")");
  return out;
}

function toast(msg, err) {
  const t = $("#toast");
  t.textContent = msg; t.className = "show" + (err ? " err" : "");
  clearTimeout(t._t); t._t = setTimeout(() => t.className = "", 3200);
}

function wita() {
  const p = Object.fromEntries(new Intl.DateTimeFormat("en-GB", {timeZone: "Asia/Makassar", hourCycle: "h23",
    day: "2-digit", month: "2-digit", year: "numeric", hour: "2-digit", minute: "2-digit", second: "2-digit"})
    .formatToParts(new Date()).map(x => [x.type, x.value]));
  return `${p.day}-${p.month}-${p.year} ${p.hour}:${p.minute}:${p.second}`;
}

/* ---------- potongan tampilan ---------- */
function ring(d) {
  const C = 2 * Math.PI * 46;
  return `<div class="ring"><svg viewBox="0 0 108 108">
    <defs><linearGradient id="g"><stop stop-color="#22C55E"/><stop offset="1" stop-color="#38BDF8"/></linearGradient></defs>
    <circle cx="54" cy="54" r="46" style="stroke:var(--track)"/>
    <circle class="val" cx="54" cy="54" r="46" stroke="url(#g)" stroke-dasharray="${C * d.free_pct / 100} ${C}"/>
  </svg><div><b>${d.free_pct}%</b><small>${t("Kosong", "Free")}</small></div></div>`;
}

function diskCard() {
  const d = S.disk;
  if (!d) return `<div class="card"><h2>${icon("hard-drive")}${t("Penyimpanan", "Disk Storage")}</h2><p class="empty-note">${t("Data disk tidak terbaca.", "Disk data is unavailable.")}</p></div>`;
  const c = {Healthy: ["c-green", "circle-check"], Warning: ["c-amber", "triangle-alert"], Critical: ["c-red", "circle-x"]}[d.health];
  return `<div class="card"><h2>${icon("hard-drive")}${t("Penyimpanan", "Disk Storage")} (DVR ${d.quota_gb} GB)</h2>
    <div class="ring-row">${ring(d)}<div>
      <div class="big">${d.free_gb} GB</div><div>${t("Tersedia", "Available")}</div>
      <div class="hint">${d.days_left == null ? t("Estimasi hari belum tersedia", "No estimate yet") : t(`Perkiraan ${d.days_left} hari lagi`, `Est. ${d.days_left} Days Remaining`)}</div>
      <div class="status ${c[0]}">${icon(c[1])}${{Healthy: t("Sehat", "Healthy"), Warning: t("Waspada", "Warning"), Critical: t("Kritis", "Critical")}[d.health]}</div>
    </div></div></div>`;
}

function ntpLabel() {
  return {Perfect: t("Sempurna", "Perfect"), Sinkron: t("Sinkron", "In sync"), "Belum sinkron": t("Belum sinkron", "Not in sync"), "Tidak diketahui": t("Tidak diketahui", "Unknown")}[S.ntp] ?? S.ntp;
}

function camStatusCard() {
  const on = S.cameras.filter(c => c.online).length, n = S.cameras.length;
  return `<div class="card"><h2>${icon("cctv")}${t("Status Kamera", "Camera Status")}</h2>
    <div class="metric-main ${on === n ? "c-green" : "c-red"}">${on}/${n} ${t("Kamera Online", "Cameras Online")}</div>
    <div class="pills">${S.cameras.map(c => `<span class="pill"><span class="dot ${c.online ? "c-green" : "c-red"}"></span>${esc(c.name)}${c.online ? "" : " — offline"}</span>`).join("")}</div>
    <div class="foot">${t("Sinkron Jam (NTP)", "NTP Sync")}: <span class="${["Perfect", "Sinkron"].includes(S.ntp) ? "c-green" : "c-amber"}">${esc(ntpLabel())}</span></div></div>`;
}

function accessCard() {
  const n = S.clients.filter(u => u.role === "staff" && u.active).length;
  return `<div class="card"><h2>${icon("lock")}${t("Kontrol Akses", "Access Control")}</h2>
    <div class="big" style="margin-top:16px;font-size:34px">${n}</div>
    <div>${t("Akun Staf Aktif", "Staff Accounts Active")}</div>
    <p class="hint">${t("Staf yang saat ini boleh melihat CCTV", "Staff who can currently view the CCTV")}</p>
    <div class="foot">Owner: ${t("Akses Penuh", "Full Access")}</div></div>`;
}

function alertCard() {
  const m = S.mute;
  return `<div class="card"><h2>${icon(m.muted ? "bell-off" : "bell")}${t("Mode Notifikasi", "Alert Mode")}</h2>
    <div class="metric-main ${m.muted ? "c-amber" : "c-green"}">${m.muted ? t(`Mati sampai ${esc(m.until)} WITA`, `Muted until ${esc(m.until)} WITA`) : t("Normal (Aktif)", "Normal (Active)")}</div>
    <p class="hint" style="margin-bottom:12px">${m.muted ? t("Notifikasi gerakan sedang dimatikan sementara.", "Motion alerts are paused for now.") : t("Anda akan diberi tahu kalau ada gerakan.", "You will be notified when motion is detected.")}</p>
    <div class="snooze">
      <button class="btn sm" data-mute="30">${icon("alarm-clock")}${t("Tunda 30 mnt", "Snooze 30m")}</button>
      <button class="btn sm" data-mute="120">${icon("alarm-clock")}${t("Tunda 2 jam", "Snooze 2h")}</button>
      <button class="btn sm" data-mute="0">${icon("bell-ring")}${t("Aktifkan Lagi", "Turn back on")}</button>
    </div></div>`;
}

function camCard(c) {
  return `<div class="card cam"><h2>${icon("video")}${esc(c.name)}${c.location ? " - " + esc(c.location) : ""}</h2>
    <div class="shot" data-snap="${esc(c.id)}">
      <img alt="${esc(c.name)}" src="/api/snapshot/${esc(c.id)}?v=${shotV}">
      <span class="badge ${c.online ? "ok" : "bad"}"><span class="dot"></span>${c.online ? "LIVE - 1080p" : "OFFLINE"}</span>
    </div>
    <div class="cam-bar"><time ${c.online ? "data-now" : ""}>${c.online ? wita() + " WITA" : c.last_seen ? t("Terakhir: ", "Last seen: ") + esc(c.last_seen) + " WITA" : t("Belum ada data", "No data yet")}</time>
      <button class="btn sm" data-snap="${esc(c.id)}">${icon("camera")}${t("Foto", "Snapshot")}</button>
      <button class="btn sm" data-clipfor="${esc(c.id)}">${icon("scissors")}${t("Minta Klip", "Request Clip")}</button>
    </div></div>`;
}

function staffCard() {
  const names = Object.fromEntries(S.cameras.map((c, i) => [c.id, i + 1]));
  const label = u => {
    const n = u.cameras.map(x => names[x]).filter(Boolean).sort();
    if (u.role === "owner") return `${t("Akses penuh", "Full access")} · ${esc(u.chat_id)}`;
    if (!n.length) return t("Belum ada kamera", "No cameras");
    return n.length === 1 ? t(`Hanya Cam ${n[0]}`, `Cam ${n[0]} only`) : "Cam " + n.join(" & ");
  };
  return `<div class="card"><h2>${icon("users")}${t("Kelola Akses Staf", "Staff Access Manager")}</h2>
    <p class="hint">${t("Geser tombol untuk memberi atau mencabut akses.", "Use the switch to grant or revoke access.")}</p>
    <div>${S.clients.map(u => `<div class="user">${icon(u.role === "owner" ? "user" : "users")}
      <div class="who"><b>${esc(u.name)}${u.role === "staff" ? t(" - Staf", " - Staff") : ""}</b><small>${label(u)}</small></div>
      ${u.role === "staff" ? `<button class="btn sm" data-edit="${esc(u.chat_id)}" aria-label="${t("Ubah kamera untuk", "Edit cameras for")} ${esc(u.name)}" title="${t("Ubah kamera", "Edit cameras")}">${icon("pencil")}</button>` : ""}
      <button class="sw" role="switch" aria-checked="${u.role === "owner" || u.active}" aria-label="${t("Akses", "Access for")} ${esc(u.name)}"
        ${u.role === "owner" ? "disabled" : `data-toggle="${esc(u.chat_id)}"`}></button>
    </div>`).join("") || `<p class="empty-note">${t("Belum ada akun.", "No accounts yet.")}</p>`}</div>
    <button class="btn full" style="margin-top:10px" data-add>${icon("user-plus")}${t("Tambah Staf", "Add New Staff")}</button></div>`;
}

function reqList() {
  return S.requests.slice(0, 6).map(r => `<div class="req">
    <div class="top"><span>${esc(r.when)} (${r.duration}s)</span><b class="${r.status === "Ready" ? "c-green" : "c-red"}">${esc(r.status === "Ready" ? t("Siap", "Ready") : t("Gagal", "Failed"))}</b></div>
    <small>${esc(r.camera)} · ${esc(tx(r.message))}${r.file ? ` · <a href="/api/clips/${encodeURIComponent(r.file)}" download>${t("Unduh", "Download")}</a>` : ""}</small>
  </div>`).join("") || `<p class="empty-note">${t("Belum ada permintaan.", "No requests yet.")}</p>`;
}

function clipCard() {
  return `<div class="card" id="clipCard"><h2>${icon("film")}${t("Minta Rekaman", "Quick Clip Request")}</h2>
    <div class="clip-grid"><form id="clipForm" novalidate>
      <div class="fields">
        <label class="f">${t("Pilih Kamera", "Select Camera")}<select class="input" name="camera"><option value="">${t("Pilih Kamera", "Select Camera")}</option>
          ${S.cameras.map(c => `<option value="${esc(c.id)}" ${c.id === clipCam ? "selected" : ""}>${esc(c.name)}${c.location ? " - " + esc(c.location) : ""}</option>`).join("")}</select></label>
        <label class="f">${t("Tanggal", "Date")} (DD-MM-YYYY)<input class="input" name="date" placeholder="17-12-2026" inputmode="numeric"></label>
        <label class="f">${t("Jam Mulai", "Start Time")} (HH:MM:SS)<input class="input" name="start" placeholder="01:12:10"></label>
        <label class="f">${t("Jam Selesai", "End Time")} (HH:MM:SS)<input class="input" name="end" placeholder="01:12:25"></label>
      </div>
      <div class="quick">${t("Isi cepat:", "Quick fill:")}
        <button type="button" class="btn sm" data-last="15">${t("15 detik terakhir", "Last 15 sec")}</button>
        <button type="button" class="btn sm" data-last="60">${t("1 menit terakhir", "Last 1 min")}</button>
        <button type="button" class="btn sm" data-last="300">${t("5 menit terakhir", "Last 5 min")}</button>
      </div>
      <button class="btn primary full big-cta">${icon("play")}<span>${t("POTONG &amp; KIRIM KLIP", "CUT &amp; SEND CLIP")}</span></button>
      <div class="form-msg" role="alert"></div>
    </form>
    <div class="recent"><h3>${t("Permintaan Terakhir", "Recent Requests")}</h3><div id="reqs">${reqList()}</div></div></div></div>`;
}

function logCard() {
  const ic = {motion: "radar", heartbeat: "heart-pulse", mute: "bell", staff: "user-cog", clip: "film"};
  return `<div class="card"><h2>${icon("history")}${t("Aktivitas Terbaru", "Recent Activity / Log")}</h2>
    <div id="logs">${S.events.slice(0, 8).map(e => `<div class="ev">${icon(ic[e.kind] || "dot")}
      <div><b>${esc(e.title)}</b><small>${esc(tx(e.detail))} · ${esc(e.time)} WITA</small></div></div>`).join("") || `<p class="empty-note">${t("Belum ada aktivitas.", "No activity yet.")}</p>`}</div></div>`;
}

const rows = list => `<div class="rows">${list.map(([k, v]) => `<div><span>${k}</span><span>${esc(v)}</span></div>`).join("")}</div>`;

const VIEWS = {
  dashboard: () => `<div class="grid4">${diskCard()}${camStatusCard()}${accessCard()}${alertCard()}</div>
    <div class="dash-low"><div class="stack"><div class="grid2">${S.cameras.map(camCard).join("")}</div>${clipCard()}</div>
    <div class="stack">${staffCard()}${logCard()}</div></div>`,
  live: () => `<div class="grid2">${S.cameras.map(camCard).join("")}</div>`,
  rekaman: clipCard,
  staff: () => `<div style="max-width:640px">${staffCard()}</div>`,
  storage: () => `<div class="grid2">${diskCard()}${S.disk ? `<div class="card"><h2>${icon("database")}${t("Rincian", "Details")}</h2>${rows([
      [t("Kapasitas DVR", "DVR capacity"), S.disk.quota_gb + " GB"], [t("Terpakai rekaman", "Used by recordings"), S.disk.used_gb + " GB"], [t("Masih tersedia", "Still available"), S.disk.free_gb + " GB"],
      [t("Perkiraan penuh", "Full in about"), S.disk.days_left == null ? t("Belum cukup data", "Not enough data") : S.disk.days_left + t(" hari lagi", " days")]])}</div>` : ""}</div>`,
  status: () => `<div class="grid2"><div class="stack">${camStatusCard()}<div class="card"><h2>${icon("server")}${t("Sistem", "System")}</h2>${rows([
      ["Mode", S.demo ? "Demo" : "Live"], [t("Folder rekaman", "Recordings folder"), S.demo ? t("Data contoh", "Sample data") : S.system.recordings_found ? t("Ditemukan", "Found") : t("Tidak ditemukan", "Not found")],
      [t("Pemotong video (ffmpeg)", "Video cutter (ffmpeg)"), S.system.ffmpeg ? t("Siap", "Ready") : t("Belum terpasang", "Not installed")],
      [t("Kirim klip ke Telegram", "Send clips to Telegram"), S.system.telegram_send ? t("Aktif", "On") : t("Belum diatur", "Not set up")], ["Port", S.system.port]])}</div></div>${logCard()}</div>`,
  settings: () => `<div class="grid2">${alertCard()}
    <div class="card"><h2>${icon("palette")}${t("Tampilan", "Appearance")}</h2>
      <p class="hint" style="margin:10px 0 14px">${t("Pilih bahasa dan tema. Pilihan tersimpan di browser ini.", "Choose your language and theme. Saved in this browser.")}</p>
      <div class="snooze"><button class="btn" data-lang></button><button class="btn" data-theme-btn></button></div></div>
    <div class="card"><h2>${icon("bot")}${t("Agent AI Oyyo", "Oyyo AI agent")}</h2>${rows([
      [t("Chat di dashboard", "Dashboard chat"), t("Aktif", "On")],
      ["Telegram", S.agent.telegram ? t("Terhubung (sudah diatur)", "Configured") : t("Belum diatur", "Not set up")],
      ["WhatsApp", S.agent.whatsapp ? t("Terhubung (sudah diatur)", "Configured") : t("Belum diatur", "Not set up")],
      [t("Jawaban AI bebas", "Free-form AI answers"), S.agent.ai ? t("Aktif", "On") : t("Belum diatur (perintah dasar saja)", "Not set up (basic commands only)")]])}
      <p class="hint">${t("Cara menghubungkan ada di README, bagian Agent Oyyo.", "Setup steps are in the README, section Agent Oyyo.")}</p></div>
    <div class="card"><h2>${icon("shield")}${t("Sesi Owner", "Owner session")}</h2>
      <p class="hint" style="margin:10px 0 14px">${t("Keluar kalau Anda memakai komputer bersama. Password Owner diatur di komputer server, tidak pernah ditampilkan di sini.", "Sign out if this is a shared computer. The Owner password is set on the server and is never shown here.")}</p>
      <button class="btn" data-logout>${icon("log-out")}${t("Keluar", "Sign out")}</button></div></div>`,
};

/* ---------- render ---------- */
const page = () => (location.hash.slice(1) in PAGES ? location.hash.slice(1) : "dashboard");

function render() {
  if (!S) return;
  // simpan isian form supaya tidak hilang saat data diperbarui
  const f = $("#clipForm"), keep = f && Object.fromEntries(new FormData(f));
  const msg = f && $(".form-msg", f).textContent;
  const p = page();
  $("#pageTitle h1").textContent = PAGES[p]()[0];
  $("#pageTitle p").textContent = PAGES[p]()[1];
  $("#view").innerHTML = VIEWS[p]();
  const nf = $("#clipForm");
  if (nf && keep) { for (const [k, v] of Object.entries(keep)) nf.elements[k].value = v; $(".form-msg", nf).textContent = msg; }
  if (nf && clipCam) { nf.elements.camera.value = clipCam; clipCam = ""; }
  document.querySelectorAll("#nav a").forEach(a => a.classList.toggle("on", a.hash === "#" + p));
  document.querySelectorAll(".shot img").forEach(img => img.addEventListener("error", () => {
    img.replaceWith(Object.assign(document.createElement("div"), {className: "empty", textContent: t("Belum ada gambar dari kamera ini", "No image from this camera yet")}));
  }));
  $("#demoNote").hidden = !S.demo;
  $("#warnNote").hidden = !S.warnings.length;
  $("#warnNote span").textContent = S.warnings.join(" ");
  const b = $("#muteBadge");
  b.className = "badge" + (S.mute.muted ? " warn" : "");
  b.innerHTML = icon(S.mute.muted ? "bell-off" : "bell") + `<span>${t("Notifikasi senyap", "Mute Alerts")}: ${S.mute.muted ? "On" : "Off"}</span>`;
  applyPrefs();
}

function applyPrefs() {
  document.documentElement.lang = lang;
  document.querySelectorAll("[data-t]").forEach(el => { const [id, en] = el.dataset.t.split("|"); el.textContent = t(id, en); });
  const light = document.documentElement.dataset.theme === "light";
  document.querySelectorAll("[data-lang]").forEach(b => { b.innerHTML = icon("languages") + (lang === "en" ? "EN" : "ID"); b.title = t("Ganti ke English", "Switch to Indonesian"); b.setAttribute("aria-label", b.title); });
  document.querySelectorAll("[data-theme-btn]").forEach(b => { b.innerHTML = icon(light ? "moon" : "sun") + (light ? t("Gelap", "Dark") : t("Terang", "Light")); });
  $("#oyyoInput").placeholder = t("Tulis pesan ke Oyyo…", "Message Oyyo…");
  $("#oyyoChips").innerHTML = (lang === "en" ? ["status", "cameras", "disk", "help"] : ["status", "kamera", "disk", "bantuan"])
    .map(c => `<button type="button" class="btn sm" data-ask="${c}">${c}</button>`).join("");
  icons();
}

function say(text, me) {
  const box = $("#oyyoMsgs"), m = Object.assign(document.createElement("div"), {className: "o-msg" + (me ? " me" : ""), textContent: text});
  box.append(m); box.scrollTop = box.scrollHeight;
  return m;
}

async function ask(text) {
  text = text.trim();
  if (!text) return;
  say(text, true);
  const wait = say("…");
  try { wait.textContent = (await api("agent", "POST", {message: text, lang})).reply; refresh(); }
  catch (err) { wait.textContent = err.message; }
  $("#oyyoMsgs").scrollTop = 1e9;
}

function toggleOyyo(open) {
  $("#oyyo").hidden = !open;
  $("#oyyoBtn").setAttribute("aria-expanded", open);
  if (open) {
    if (!$("#oyyoMsgs").children.length) say(t("Halo, saya Oyyo. Ada yang bisa saya bantu? Ketik bantuan untuk melihat perintahnya.", "Hi, I'm Oyyo. How can I help? Type help to see what I can do."));
    $("#oyyoInput").focus();
  }
}

function online(ok) {
  const b = $("#sysBadge");
  b.className = "badge " + (ok ? "ok" : "bad");
  b.lastElementChild.textContent = ok ? "SYSTEM ONLINE (WITA)" : "SYSTEM OFFLINE";
}

async function refresh() {
  try { S = await api("state"); online(true); shotV = Date.now(); render(); }
  catch { online(false); }
}

function showLogin() {
  $("#app").hidden = true; $("#login").hidden = false;
  document.querySelectorAll("dialog[open]").forEach(d => d.close());
  applyPrefs();
}

async function start() {
  const s = await api("session");
  if (!s.authenticated) return showLogin();
  $("#login").hidden = true; $("#app").hidden = false;
  await refresh();
}

function openStaff(user) {
  editing = user || null;
  const f = $("#staffForm");
  f.reset();
  $("#staffTitle").textContent = user ? t("Ubah akses kamera", "Edit camera access") : t("Tambah Staf", "Add New Staff");
  $("#staffHint").textContent = user ? t("Centang kamera yang boleh dilihat staf ini.", "Tick the cameras this staff member may view.") : t("chat_id bisa didapat staf dengan mengirim pesan ke @userinfobot di Telegram.", "Staff can get their chat_id by messaging @userinfobot on Telegram.");
  f.elements.chat_id.value = user ? user.chat_id : "";
  f.elements.name.value = user ? user.name : "";
  f.elements.chat_id.disabled = f.elements.name.disabled = !!user;
  $("#camChecks").innerHTML = S.cameras.map(c => `<label><input type="checkbox" value="${esc(c.id)}" ${user?.cameras.includes(c.id) ? "checked" : ""}>${esc(c.name)}${c.location ? " - " + esc(c.location) : ""}</label>`).join("");
  $(".form-msg", f).textContent = "";
  $("#staffModal").showModal();
}

/* ---------- interaksi ---------- */
document.addEventListener("click", async e => {
  const t_ = e.target.closest("[data-lang],[data-theme-btn],[data-ask],#oyyoBtn,#oyyoClose");
  if (t_) {
    if (t_.matches("[data-lang]")) {
      lang = lang === "en" ? "id" : "en"; store.set("cortex-lang", lang);
      $("#oyyoMsgs").replaceChildren();
      if (!$("#oyyo").hidden) toggleOyyo(true);
      if (!$("#app").hidden && S) { render(); refresh(); online(true); } else applyPrefs();
    } else if (t_.matches("[data-theme-btn]")) {
      const v = document.documentElement.dataset.theme === "light" ? "dark" : "light";
      document.documentElement.dataset.theme = v; store.set("cortex-theme", v); applyPrefs();
    } else if (t_.matches("[data-ask]")) ask(t_.dataset.ask);
    else toggleOyyo(t_.id === "oyyoBtn" && $("#oyyo").hidden);
    return;
  }
  const el = e.target.closest("[data-mute],[data-snap],[data-clipfor],[data-add],[data-edit],[data-toggle],[data-last],[data-close],[data-logout]");
  if (!el) return;
  const d = el.dataset;
  try {
    if ("close" in d) el.closest("dialog").close();
    else if ("mute" in d) {
      S.mute = await api("mute", "POST", {minutes: +d.mute});
      toast(S.mute.muted ? t(`Notifikasi dimatikan sampai ${S.mute.until} WITA`, `Alerts muted until ${S.mute.until} WITA`) : t("Notifikasi aktif kembali", "Alerts are back on"));
      await refresh();
    } else if ("snap" in d) {
      const src = `/api/snapshot/${d.snap}?v=${Date.now()}`, v = $("#viewer");
      $("img", v).src = src;
      $("a", v).href = src; $("a", v).download = `${d.snap}_${wita().replace(/[ :]/g, "-")}.jpg`;
      v.showModal();
    } else if ("clipfor" in d) {
      clipCam = d.clipfor;
      if (page() === "live") location.hash = "rekaman";
      else { $("#clipForm").elements.camera.value = clipCam; clipCam = ""; $("#clipCard").scrollIntoView({behavior: "smooth"}); }
    } else if ("add" in d) openStaff();
    else if ("edit" in d) openStaff(S.clients.find(u => u.chat_id === d.edit));
    else if ("toggle" in d) {
      const u = S.clients.find(u => u.chat_id === d.toggle);
      el.disabled = true;
      try { await api("staff/" + encodeURIComponent(d.toggle), "PATCH", {active: !u.active}); }
      finally { el.disabled = false; }
      toast(u.active ? t(`Akses ${u.name} dimatikan`, `Access for ${u.name} turned off`) : t(`Akses ${u.name} diaktifkan`, `Access for ${u.name} turned on`));
      await refresh();
    } else if ("last" in d) {
      const end = new Date(Date.now() - 2000), start = new Date(end - d.last * 1000);
      const fm = x => new Intl.DateTimeFormat("en-GB", {timeZone: "Asia/Makassar", hourCycle: "h23", hour: "2-digit", minute: "2-digit", second: "2-digit"}).format(x);
      const day = new Intl.DateTimeFormat("en-GB", {timeZone: "Asia/Makassar", day: "2-digit", month: "2-digit", year: "numeric"}).format(start).replaceAll("/", "-");
      const f = $("#clipForm").elements;
      f.date.value = day; f.start.value = fm(start); f.end.value = fm(end);
    } else if ("logout" in d) {
      await api("logout", "POST", {});
      await start();
      if (!$("#app").hidden) toast(t("Mode demo lokal tidak memerlukan login", "Local demo mode doesn't need a login"));
    }
  } catch (err) { toast(err.message, true); }
});

document.addEventListener("submit", async e => {
  e.preventDefault();
  const f = e.target;
  if (f.id === "oyyoForm") { const i = $("#oyyoInput"), v = i.value; i.value = ""; return ask(v); }
  if (f.id === "loginForm") {
    try { await api("login", "POST", {password: $("#password").value}); $("#password").value = ""; $("#loginMsg").textContent = ""; await start(); }
    catch (err) { $("#loginMsg").textContent = err.message; }
  } else if (f.id === "staffForm") {
    const cameras = [...f.querySelectorAll("#camChecks input:checked")].map(x => x.value);
    const bad = !editing && !/^-?\d{5,20}$/.test(f.elements.chat_id.value.trim()) ? t("chat_id harus berupa angka (5-20 digit).", "chat_id must be a number (5-20 digits).")
      : !editing && !f.elements.name.value.trim() ? t("Nama wajib diisi.", "Name is required.") : !cameras.length ? t("Pilih minimal satu kamera.", "Select at least one camera.") : "";
    if (bad) { $(".form-msg", f).textContent = bad; return; }
    try {
      if (editing) await api("staff/" + encodeURIComponent(editing.chat_id), "PATCH", {cameras});
      else await api("staff", "POST", {chat_id: f.elements.chat_id.value, name: f.elements.name.value, cameras});
      $("#staffModal").close();
      toast(editing ? t("Akses kamera diperbarui", "Camera access updated") : t("Staf baru ditambahkan", "Staff member added"));
      await refresh();
    } catch (err) { $(".form-msg", f).textContent = err.message; }
  } else if (f.id === "clipForm") {
    const btn = $(".big-cta", f), label = $("span", btn), out = $(".form-msg", f);
    out.textContent = "";
    const v = Object.fromEntries(new FormData(f)), T = /^([01]\d|2[0-3]):[0-5]\d:[0-5]\d$/;
    const dm = v.date.match(/^(\d{2})-(\d{2})-(\d{4})$/);
    const real = dm && new Date(Date.UTC(dm[3], dm[2] - 1, dm[1])).toISOString().startsWith(`${dm[3]}-${dm[2]}-${dm[1]}`);
    let bad = !v.camera ? t("Pilih kamera dulu.", "Choose a camera first.") : !real ? t("Isi tanggal dengan format DD-MM-YYYY, contoh 17-12-2026.", "Enter the date as DD-MM-YYYY, e.g. 17-12-2026.")
      : !T.test(v.start) || !T.test(v.end) ? t("Isi jam dengan format HH:MM:SS, contoh 01:12:10.", "Enter times as HH:MM:SS, e.g. 01:12:10.") : "";
    if (!bad) {
      const at = t => Date.parse(`${dm[3]}-${dm[2]}-${dm[1]}T${t}+08:00`);
      let a = at(v.start), b = at(v.end); if (b <= a) b += 864e5;
      bad = b - a > 6e5 ? t("Durasi maksimal 10 menit. Periksa jam mulai dan jam selesai.", "Maximum length is 10 minutes. Check the start and end time.") : b > Date.now() ? t("Waktu yang dipilih belum terjadi.", "The selected time is in the future.") : "";
    }
    if (bad) { out.textContent = bad; return; }
    btn.disabled = true; label.textContent = t("Sedang memotong…", "Cutting…");
    try {
      const r = await api("clip", "POST", Object.fromEntries(new FormData(f)));
      toast(tx(r.message), r.status !== "Ready");
      await refresh();
    } catch (err) { out.textContent = err.message; }
    finally {
      const b = $("#clipForm .big-cta");
      if (b) { b.disabled = false; $("span", b).textContent = t("POTONG & KIRIM KLIP", "CUT & SEND CLIP"); }
    }
  }
});

$("#menuBtn").addEventListener("click", () => $("#nav").classList.toggle("open"));
window.addEventListener("hashchange", () => { $("#nav").classList.remove("open"); render(); window.scrollTo(0, 0); });
applyPrefs();
setInterval(() => {
  const now = wita() + " WITA";
  $("#clock").textContent = now;
  document.querySelectorAll("time[data-now]").forEach(t => t.textContent = now);
}, 1000);
$("#clock").textContent = wita() + " WITA";
setInterval(() => {
  const busy = $("#app").hidden || document.querySelector("dialog[open], .big-cta:disabled") || document.activeElement?.closest("#clipForm");
  if (!busy && !document.hidden) refresh();
}, 15000);
start().catch(err => toast(err.message, true));
