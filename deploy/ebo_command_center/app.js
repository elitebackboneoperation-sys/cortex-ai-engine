(function () {
  "use strict";

  var params = new URLSearchParams(window.location.search);
  var bridgeFromUrl = params.get("bridge");
  if (bridgeFromUrl) localStorage.setItem("ebo_bridge", bridgeFromUrl);
  var BRIDGE = localStorage.getItem("ebo_bridge") || "http://192.168.1.124:8100";
  var LAST_EVENT_ID = 0;
  var AUDIO_ENABLED = localStorage.getItem("ebo_audio") === "1";
  var audioUnlocked = AUDIO_ENABLED;

  function $(id) { return document.getElementById(id); }

  // ---- Clock (WITA) ----
  function updateClock() {
    var now = new Date();
    var opts = { timeZone: "Asia/Makassar" };
    var time = now.toLocaleTimeString("id-ID", Object.assign({}, opts, { hour12: false }));
    var date = now.toLocaleDateString("id-ID", Object.assign({}, opts, { weekday: "long", day: "2-digit", month: "long", year: "numeric" }));
    $("clockTime").textContent = time;
    $("clockDate").textContent = date;
  }
  updateClock();
  setInterval(updateClock, 1000);

  // ---- Weather (Denpasar) ----
  function fetchWeather() {
    fetch("https://api.open-meteo.com/v1/forecast?latitude=-8.65&longitude=115.22&current_weather=true")
      .then(function (r) { return r.json(); })
      .then(function (d) {
        var c = d && d.current_weather;
        if (c) {
          $("weatherText").textContent = c.temperature + " C, angin " + c.windspeed + " km/h";
        } else {
          $("weatherText").textContent = "n/a";
        }
      })
      .catch(function () { $("weatherText").textContent = "offline"; });
  }
  fetchWeather();
  setInterval(fetchWeather, 600000);

  // ---- Audio enable ----
  var audioBtn = $("audioEnableBtn");
  function syncAudioBtn() {
    if (audioUnlocked) audioBtn.classList.add("hidden");
    else audioBtn.classList.remove("hidden");
  }
  syncAudioBtn();
  audioBtn.addEventListener("click", function () {
    var a = new Audio();
    a.src = "data:audio/wav;base64,UklGRigAAABXQVZFZm10IBIAAAABAAEARKwAAIhYAQACABAAAABkYXRhAgAAAAEA";
    a.play().then(function () { audioUnlocked = true; localStorage.setItem("ebo_audio", "1"); syncAudioBtn(); }).catch(function () {});
  });

  function playAudio(url) {
    if (!audioUnlocked || !url) return;
    try { new Audio(url).play().catch(function () {}); } catch (e) {}
  }

  // ---- Bridge polling ----
  function bridgeFetch(path) {
    return fetch(BRIDGE + path, { cache: "no-store" }).then(function (r) { return r.json(); });
  }

  function setNetStatus(id, up) {
    var el = $(id);
    if (!el) return;
    if (up === true) { el.textContent = "UP"; el.className = "net-status status-up"; }
    else if (up === false) { el.textContent = "DOWN"; el.className = "net-status status-down"; }
    else { el.textContent = "--"; el.className = "net-status status-unknown"; }
  }

  function refreshMetrics() {
    bridgeFetch("/api/stb/metrics")
      .then(function (d) {
        if (typeof d.cpu_percent === "number") $("cpuVal").textContent = d.cpu_percent.toFixed(0) + "%";
        if (typeof d.ram_free_gb === "number") $("ramVal").textContent = d.ram_free_gb.toFixed(1) + " GB";
      })
      .catch(function () {});
  }

  function refreshHealth() {
    bridgeFetch("/api/network/health")
      .then(function (d) {
        var items = (d && d.items) || [];
        var map = {};
        items.forEach(function (it) { map[it.name] = it.status === "UP"; });
        setNetStatus("stPihole", map["Pi-hole"]);
        setNetStatus("stKuma", map["Uptime Kuma"]);
        setNetStatus("stPortainer", map["Portainer"]);
        setNetStatus("stVault", map["Vaultwarden"]);
      })
      .catch(function () {});
  }

  function refreshTailscale() {
    bridgeFetch("/api/tailscale")
      .then(function (d) {
        var badge = $("tailscaleBadge");
        var st = (d && d.status) || "unknown";
        if (st === "Connected") { badge.textContent = "Tailscale: Connected"; badge.className = "badge badge-ok"; }
        else { badge.textContent = "Tailscale: " + st; badge.className = "badge badge-bad"; }
      })
      .catch(function () { $("tailscaleBadge").textContent = "Tailscale: offline"; $("tailscaleBadge").className = "badge badge-bad"; });
  }

  function setState(state) {
    var wrap = $("holoWrap");
    wrap.classList.remove("state-standby", "state-speaking");
    if (state === "speaking" || state === "thinking") {
      wrap.classList.add("state-speaking");
      $("ossoStatus").textContent = state === "thinking" ? "Memproses..." : "Berbicara";
    } else {
      wrap.classList.add("state-standby");
      $("ossoStatus").textContent = "Standby";
    }
  }

  function pushActivity(ev) {
    var ul = $("activityLog");
    var li = document.createElement("li");
    var t = document.createElement("span");
    t.className = "al-time";
    t.textContent = ev.time || "";
    var m = document.createElement("span");
    m.className = "al-msg";
    m.textContent = (ev.status ? "[" + ev.status + "] " : "") + (ev.message || "");
    li.appendChild(t);
    li.appendChild(m);
    ul.insertBefore(li, ul.firstChild);
    while (ul.children.length > 20) ul.removeChild(ul.lastChild);
  }

  function pollEvents() {
    bridgeFetch("/api/events?since=" + LAST_EVENT_ID)
      .then(function (d) {
        var evs = (d && d.events) || [];
        evs.forEach(function (ev) {
          LAST_EVENT_ID = Math.max(LAST_EVENT_ID, ev.id || 0);
          if (ev.message) $("ossoMessage").textContent = ev.message;
          setState(ev.status || "idle");
          pushActivity(ev);
          if (ev.status === "speaking" && ev.audio_url) playAudio(ev.audio_url);
          if (ev.status === "speaking") scheduleRevert();
          if (ev.status === "idle") setState("idle");
        });
        // revert to standby after speaking if no new events
      })
      .catch(function () {});
  }

  // Revert to standby 8s after last speaking event
  var revertTimer = null;
  function scheduleRevert() {
    if (revertTimer) clearTimeout(revertTimer);
    revertTimer = setTimeout(function () { setState("idle"); }, 8000);
  }

  // Wrap setState to schedule revert on speaking
  var _setState = setState;
  // (keep simple: poll handles)

  refreshMetrics();
  refreshHealth();
  refreshTailscale();
  pollEvents();

  setInterval(refreshMetrics, 10000);
  setInterval(refreshHealth, 15000);
  setInterval(refreshTailscale, 20000);
  setInterval(pollEvents, 2500);

  // initial standby
  setState("idle");
})();
