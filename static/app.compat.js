/* Gerado de static/app.js com esbuild --target=chrome53 para TVs antigas. Nao editar a mao. */
var __async = (__this, __arguments, generator) => {
  return new Promise((resolve, reject) => {
    var fulfilled = (value) => {
      try {
        step(generator.next(value));
      } catch (e) {
        reject(e);
      }
    };
    var rejected = (value) => {
      try {
        step(generator.throw(value));
      } catch (e) {
        reject(e);
      }
    };
    var step = (x) => x.done ? resolve(x.value) : Promise.resolve(x.value).then(fulfilled, rejected);
    step((generator = generator.apply(__this, __arguments)).next());
  });
};
const $ = (s, r = document) => r.querySelector(s);
const $$ = (s, r = document) => Array.prototype.slice.call((r || document).querySelectorAll(s));
const store = {
  get(key, def) {
    try {
      const value = JSON.parse(localStorage.getItem("lyplay:" + key));
      return value === null || value === void 0 ? def : value;
    } catch (e) {
      return def;
    }
  },
  set(key, val) {
    try {
      localStorage.setItem("lyplay:" + key, JSON.stringify(val));
    } catch (e) {
    }
  }
};
let me = null;
function userName() {
  return me && me.name || "Usu\xE1rio";
}
function isAdmin() {
  return !!(me && me.role === "admin");
}
function applyAdminVisibility() {
  const admin = isAdmin();
  ["#linksBtn", "#reloadBtn"].forEach((sel) => {
    const el = $(sel);
    if (el) el.classList.toggle("hide", !admin);
  });
  const explore = document.querySelector('[data-tab="explore"]');
  if (explore) explore.classList.toggle("hide", !admin);
  if (!admin && ui.tab === "explore") ui.tab = "home";
}
function csrfToken() {
  const m = document.cookie.match(/(?:^|; )lyplay_csrf=([^;]+)/);
  return (m ? decodeURIComponent(m[1]) : "") || me && me.csrf || "";
}
let appState = { progress: {}, favorites: [] };
function loadState() {
  return __async(this, null, function* () {
    try {
      const data = yield api("/api/state");
      appState = { progress: data.progress || {}, favorites: data.favorites || [] };
      yield migrateLocalState();
    } catch (e) {
      appState = { progress: store.get("progress", {}), favorites: store.get("favorites", []) };
    }
  });
}
function migrateLocalState() {
  return __async(this, null, function* () {
    if (!me || me.id !== "leonardo" || store.get("stateMigrated", false)) return;
    const localP = store.get("progress", {}) || {};
    const localF = store.get("favorites", []) || [];
    const changes = {};
    const merged = {};
    let hasProgress = false;
    for (const key of Object.keys(localP)) {
      const val = localP[key];
      const atual = appState.progress[key];
      if (!atual || (val.updated || 0) > (atual.updated || 0)) {
        merged[key] = val;
        hasProgress = true;
      }
    }
    if (hasProgress) changes.progress = merged;
    if (localF.length && !appState.favorites.length) changes.favorites = localF;
    if (Object.keys(changes).length) {
      try {
        const data = yield apiPost("/api/state", changes);
        appState = { progress: data.progress || {}, favorites: data.favorites || [] };
      } catch (e) {
        return;
      }
    }
    store.set("stateMigrated", true);
  });
}
function saveProgressEntry(key, value) {
  const anterior = appState.progress[key];
  appState.progress[key] = value;
  return apiPost("/api/state", { progress: { [key]: value } }).catch((e) => {
    if (anterior === void 0) delete appState.progress[key];
    else appState.progress[key] = anterior;
    throw e;
  });
}
function removeStateEntry(key) {
  const anterior = appState.progress[key];
  delete appState.progress[key];
  return apiPost("/api/state", { removeProgress: [key] }).catch((e) => {
    if (anterior !== void 0) appState.progress[key] = anterior;
    throw e;
  });
}
function saveFavorites(favs) {
  const anterior = appState.favorites;
  appState.favorites = favs;
  return apiPost("/api/state", { favorites: favs }).catch((e) => {
    appState.favorites = anterior;
    throw e;
  });
}
function beaconState(changes) {
  try {
    const payload = Object.assign({}, changes, { _csrf: csrfToken() });
    navigator.sendBeacon(
      "/api/state",
      new Blob([JSON.stringify(payload)], { type: "application/json" })
    );
  } catch (e) {
  }
}
let library = [];
let ui = { tab: "home", query: "", seasonParam: null, sort: store.get("sort", "az") };
const state = {
  item: null,
  ep: 1,
  sources: [],
  subtitles: [],
  seasons: [],
  episodes: [],
  quality: null,
  subtitle: "",
  player: null,
  hls: null,
  saveTimer: null,
  lastSaved: 0,
  closingPlayer: false
};
function esc(s) {
  return String(s === null || s === void 0 ? "" : s).replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[c]);
}
function js(s) {
  return esc(String(s === null || s === void 0 ? "" : s).replace(/\\/g, "\\\\").replace(/'/g, "\\'").replace(/"/g, '\\"').replace(/\r/g, "\\r").replace(/\n/g, "\\n"));
}
function pad2(n) {
  return n < 10 ? "0" + n : String(n);
}
function fmtTime(s) {
  if (!isFinite(s) || s < 0) return "0:00";
  s = Math.floor(s);
  const h = Math.floor(s / 3600), m = Math.floor(s % 3600 / 60), sec = s % 60;
  return (h ? h + ":" : "") + (h ? pad2(m) : String(m)) + ":" + pad2(sec);
}
function pct(progress) {
  return appState.progress[progressKey(progress.itemId, progress.seasonParam, progress.ep)] || null;
}
function progressKey(itemId, seasonParam, ep) {
  return `${itemId}|${seasonParam || ""}|${ep}`;
}
function pctForKey(key) {
  return appState.progress[key] || null;
}
function titleOf(item) {
  return item.title || item.rawName || "Sem t\xEDtulo";
}
function seasonOf(item, sp) {
  return (item.seasons || []).find((s) => s.param === sp);
}
function normalizeSearchText(value) {
  return String(value || "").toLowerCase().normalize("NFD").replace(/[\u0300-\u036f]/g, "");
}
function searchSeasonQuery(query) {
  var text = normalizeSearchText(query);
  var m = text.match(/^(.*?)\s*(?:temporada|temp|season)\s*(\d+)\s*$/);
  if (!m) m = text.match(/^(.*?)\s*t\s*(\d+)\s*$/);
  if (!m || !m[1].trim()) return null;
  return { base: m[1].trim(), number: parseInt(m[2], 10) };
}
function seasonByNumber(item, number) {
  return (item.seasons || []).find((s) => {
    var m = String(s.name || "").match(/\d+/);
    return m && parseInt(m[0], 10) === number;
  }) || null;
}
function findLibraryItem(id) {
  if (!id) return null;
  return library.find((i) => i.id === id || i.parentId === id || (i.ids && i.ids.indexOf(id) >= 0)) || null;
}
function seasonCountText(item) {
  var n = (item.seasons || []).filter((s) => s.episodes > 0).length || 1;
  return n + " temporada" + (n > 1 ? "s" : "");
}
function seasonShortLabel(s, idx) {
  var m = String(s.name || "").match(/\d+/);
  return "T" + (m ? m[0] : idx + 1);
}
function itemSearchText(item) {
  var parts = [titleOf(item), item.rawName || "", (item.langs || []).join(" "), item.description || ""];
  (item.seasons || []).forEach((s) => {
    parts.push(titleOf(item) + " " + (s.name || ""));
    parts.push(s.name || "");
  });
  return normalizeSearchText(parts.join(" "));
}
function clearSearch() {
  ui.query = "";
  const input = $("#search");
  if (input) { input.value = ""; input.focus(); }
  updateSearchClear();
  renderGrid();
}
function updateSearchClear() {
  const btn = $("#searchClear");
  if (btn) btn.classList.toggle("hide", !ui.query.trim());
}
function compareNatural(a, b) {
  const ax = normalizeSearchText(titleOf(a)).match(/\d+|\D+/g) || [];
  const bx = normalizeSearchText(titleOf(b)).match(/\d+|\D+/g) || [];
  const n = Math.min(ax.length, bx.length);
  for (let i = 0; i < n; i++) {
    if (/^\d+$/.test(ax[i]) && /^\d+$/.test(bx[i])) {
      const diff = parseInt(ax[i], 10) - parseInt(bx[i], 10);
      if (diff) return diff;
    } else if (ax[i] !== bx[i]) {
      return ax[i] < bx[i] ? -1 : 1;
    }
  }
  return ax.length - bx.length;
}
function latestProgressFor(item) {
  const list = allProgressFor(item).sort((x, y) => (y.updated || 0) - (x.updated || 0));
  return list.length ? list[0] : null;
}
function sortLibraryItems(items) {
  const out = items.slice();
  if (ui.sort === "recent") {
    out.sort((a, b) => {
      const pa = latestProgressFor(a);
      const pb = latestProgressFor(b);
      const diff = ((pb && pb.updated) || 0) - ((pa && pa.updated) || 0);
      return diff || compareNatural(a, b);
    });
  } else {
    out.sort(compareNatural);
  }
  return out;
}
function relevanceTier(item, q, wanted) {
  const title = normalizeSearchText(titleOf(item));
  const base = wanted ? wanted.base : q;
  if (title.startsWith(base)) return 0;
  if (title.includes(base)) return 1;
  if (wanted && seasonByNumber(item, wanted.number)) return 2;
  if ((item.seasons || []).some((s) => normalizeSearchText(s.name).includes(q))) return 2;
  return 3;
}
function api(_0) {
  return __async(this, arguments, function* (path, opts = {}) {
    const headers = Object.assign({}, opts.headers || {});
    if (opts.method && opts.method !== "GET") headers["X-CSRF-Token"] = csrfToken();
    const r = yield fetch(path, Object.assign({ credentials: "same-origin" }, opts, { headers }));
    if (r.status === 401 && path !== "/api/login") {
      me = null;
      appState = { progress: {}, favorites: [] };
      library = [];
      renderProfileButton();
      showLogin("Sua sess\xE3o expirou. Entre novamente.", true);
    }
    let j = {};
    try {
      j = yield r.json();
    } catch (e) {
    }
    if (!r.ok) {
      const err = new Error(j.error || "Erro na requisi\xE7\xE3o");
      Object.assign(err, j, { status: r.status });
      throw err;
    }
    return j;
  });
}
function loadLibrary(reload = false) {
  return __async(this, null, function* () {
    const main = $("#loading");
    main.classList.remove("hide");
    try {
      const data = reload ? yield apiPost("/api/reload") : yield api("/api/library");
      library = data.items;
      store.set("library", library);
      api("/api/link-hosts").then((l) => store.set("hosts", l.hosts || [])).catch(() => {
      });
      render();
    } catch (e) {
      library = store.get("library", []);
      $("#loading").textContent = "N\xE3o foi poss\xEDvel carregar os sites: " + e.message;
      $("#loading").innerHTML += '<button class="btn" onclick="loadLibrary(true)">Tentar novamente</button>';
      return;
    }
    main.classList.add("hide");
  });
}
function render() {
  renderContinue();
  renderGrid();
  updateNav();
}
function isFinished(p) {
  return p && p.duration > 0 && p.time >= p.duration - 2;
}
function renderContinue() {
  if (ui.query.trim() || ui.tab !== "home") {
    $("#continueSection").classList.add("hide");
    return;
  }
  const progress = appState.progress;
  const entries = Object.keys(progress).map((key) => [key, progress[key]]).filter(([, p]) => p.time > 5 && p.duration > 0 && !isFinished(p)).sort((a, b) => (b[1].updated || 0) - (a[1].updated || 0)).slice(0, 8);
  const sec = $("#continue");
  $("#continueSection").classList.toggle("hide", !entries.length);
  sec.innerHTML = entries.map(([key, p]) => {
    const item = findLibraryItem(p.itemId) || findLibraryItem(p.parentId);
    if (!item) return "";
    const done = Math.min(100, Math.round(p.time / p.duration * 100));
    const epLabel = item.category === "movie" ? "Filme" : `Ep ${p.ep}`;
    const season = seasonOf(item, p.seasonParam);
    return `<article class="continue-card" onclick="openDetail('${js(item.id)}')">
      <div class="continue-poster">
        ${posterHtml(item, false, true)}
        <button class="playmini" onclick="event.stopPropagation();play('${js(item.id)}', ${p.ep}, '${js(p.seasonParam || "")}')">\u25B6</button>
      </div>
      <div class="continue-info">
        <b>${esc(titleOf(item))}</b>
        <small>${esc(season ? season.name + " \u2022 " : "")}${epLabel} \u2022 ${fmtTime(p.duration - p.time)} restantes</small>
        <div class="bar"><i style="width:${done}%"></i></div>
      </div>
      <button class="x" title="Remover" onclick="event.stopPropagation();removeProgress('${js(key)}')">\xD7</button>
    </article>`;
  }).join("");
  fixCachedCovers(sec);
}
function imgUrl(src, host = "") {
  if (!src) return "";
  let url = "/image?url=" + encodeURIComponent(src);
  if (host) url += "&host=" + encodeURIComponent(host);
  return url;
}
function fixCachedCovers(root) {
  const scope = root || document;
  scope.querySelectorAll("img[data-cover]").forEach((img) => {
    if (!img.complete) return;
    if (img.naturalWidth > 0) img.classList.add("loaded");
    else coverError(img);
  });
}
function coverError(img) {
  if (!img.dataset.retried) {
    img.dataset.retried = "1";
    img.src = img.src + (img.src.includes("?") ? "&" : "?") + "retry=1";
    return;
  }
  img.style.display = "none";
}
function posterHtml(item, big = false, prio = false) {
  const fallback = `<span class="poster-fallback">${esc(titleOf(item))}</span>`;
  const src = item.coverId ? "/covers/" + item.coverId + (big ? "/full" : "/card") : imgUrl(item.cover || item.backdrop, item.host);
  if (!src) return fallback;
  const loading = prio || big ? "eager" : "lazy";
  const fetchprio = prio ? ' fetchpriority="high"' : "";
  return `${fallback}<img data-cover="1" src="${esc(src)}" alt="" loading="${loading}" decoding="async"${fetchprio} onload="this.classList.add('loaded')" onerror="coverError(this)">`;
}
let filterPt = store.get("filterPt", false);
function updatePtButton() {
  const b = $("#ptBtn");
  if (!b) return;
  b.classList.toggle("on", filterPt);
  b.setAttribute("aria-pressed", String(filterPt));
  b.textContent = filterPt ? "🇧🇷 PT: ligado" : "🇧🇷 PT: desligado";
}
let layoutInfo = window.LYPlayLayout ? window.LYPlayLayout.initial : { manual: null, detected: "desktop", mode: "desktop" };
function syncLayoutButton() {
  const b = $("#mobileBtn");
  if (!b) return;
  const on = layoutInfo.mode === "mobile";
  b.classList.toggle("on", on);
  b.setAttribute("aria-pressed", String(on));
  b.title = on ? "Usar layout desktop neste navegador" : "Ativar layout compacto para celular neste navegador";
  b.textContent = on ? "\u{1F5A5} Desktop" : "\u{1F4F1} Celular";
}
function applyLayout() {
  if (!window.LYPlayLayout) return layoutInfo;
  layoutInfo = window.LYPlayLayout.apply();
  syncLayoutButton();
  syncPlayerLayout();
  return layoutInfo;
}
function toggleMobileMode() {
  const atual = applyLayout().mode;
  const proximo = atual === "mobile" ? "desktop" : "mobile";
  if (window.LYPlayLayout) window.LYPlayLayout.write(proximo);
  applyLayout();
  toast(proximo === "mobile" ? "Modo celular ativado neste navegador" : "Modo desktop ativado neste navegador");
}
function hasPtAudio(item) {
  const raw = String(item.rawName || "").toLowerCase();
  if (/portugu[eê]s dublado|dublagem portugu[eê]s|áudio portugu[eê]s|audio portugu[eê]s/.test(raw)) return true;
  return !!item.variantLabel && /^áudio pt$/i.test(item.variantLabel);
}
function renderGrid() {
  return __async(this, null, function* () {
    if (ui.tab === "explore") return renderExplore();
    $("#exploreHelp").classList.add("hide");
    if (ui.tab !== "home" || ui.query.trim()) $("#continueSection").classList.add("hide");
    const favs = appState.favorites;
    let items = library;
    if (ui.tab === "anime") items = items.filter((i) => i.category === "series" && i.anime);
    if (ui.tab === "series") items = items.filter((i) => i.category === "series" && !i.anime);
    if (ui.tab === "movies") items = items.filter((i) => i.category === "movie");
    if (ui.tab === "favorites") items = items.filter((i) => favs.includes(i.id));
    if (filterPt) items = items.filter(hasPtAudio);
    const q = normalizeSearchText(ui.query.trim());
    const wantedSeason = searchSeasonQuery(ui.query);
    if (q) items = items.filter((i) => {
      if (itemSearchText(i).includes(q)) return true;
      return wantedSeason && itemSearchText(i).includes(wantedSeason.base) && !!seasonByNumber(i, wantedSeason.number);
    });
    items = sortLibraryItems(items);
    if (q) {
      items = items.slice().sort((a, b) => relevanceTier(a, q, wantedSeason) - relevanceTier(b, q, wantedSeason));
    }
    const libraryTitle = $("#libraryTitle");
    if (libraryTitle) {
      libraryTitle.textContent = ui.tab === "favorites" ? "Favoritos" : ui.tab === "anime" ? "Animes" : ui.tab === "series" ? "Séries" : ui.tab === "movies" ? "Filmes" : "Sua biblioteca";
    }
    $("#resultCount").textContent = `${items.length} t\xEDtulo${items.length === 1 ? "" : "s"}` + (filterPt ? " \xB7 s\xF3 \xE1udio PT" : "");
    const emptyMsg = q ? `<div class="empty">Nada encontrado para “${esc(ui.query.trim())}”.<br><button class="btn" onclick="clearSearch()">Limpar busca</button></div>` : `<div class="empty">Nada aqui ainda.</div>`;
    $("#grid").innerHTML = items.map((item, idx) => {
      const p = allProgressFor(item).sort((a, b) => (b.updated || 0) - (a.updated || 0))[0];
      const wantedEntry = wantedSeason ? seasonByNumber(item, wantedSeason.number) : null;
      const wantedParam = wantedEntry ? wantedEntry.param : "";
      return `<article class="card" onclick="openDetail('${js(item.id)}'${wantedParam ? `,'${js(wantedParam)}'` : ''})">
      <div class="poster">
        ${posterHtml(item, false, idx < 12)}
        <span class="badge">${item.category === "movie" ? "FILME" : item.anime ? "ANIME" : "S\xC9RIE"}</span>
        ${(item.langs || []).some((l) => normalizeSearchText(l) === "pt" || normalizeSearchText(l) === "pt-br") ? `<span class="lang">🇧🇷 Áudio PT</span>` : ((item.langs || []).length ? `<span class="lang">${esc(item.langs.slice(0, 2).join(" \xB7 "))}</span>` : "")}
        <button class="fav ${favs.includes(item.id) ? "on" : ""}" title="Favorito" aria-label="Favoritar" aria-pressed="${favs.includes(item.id)}" onclick="event.stopPropagation();toggleFav('${js(item.id)}')">${favs.includes(item.id) ? "♥" : "♡"}</button>
        ${p && p.duration ? `<div class="cardbar"><i style="width:${Math.min(100, Math.round(p.time / p.duration * 100))}%"></i></div>` : ""}
      </div>
      <h3>${esc(titleOf(item))}</h3>
      <p>${item.unavailable ? "Site indispon\xEDvel" : item.category === "movie" ? "Filme" : seasonCountText(item)}${item.year ? " \xB7 " + esc(item.year) : ""}</p>
    </article>`;
    }).join("") || emptyMsg;
    fixCachedCovers($("#grid"));
  });
}
let exploreToken = 0;
let pendingLink = null;
function renderExplore() {
  return __async(this, null, function* () {
    $("#exploreHelp").classList.remove("hide");
    const box = $("#siteButtons");
    const hosts = store.get("hosts", []);
    box.innerHTML = hosts.map((h) => `<button class="sitebtn" onclick="openSiteSearch('${js(h)}')">${esc(h)} \u2197</button>`).join("");
    const q = ui.query.trim();
    $("#resultCount").textContent = q ? "Buscando\u2026" : "Digite um nome para explorar";
    if (q.length < 2) {
      $("#grid").innerHTML = `<div class="empty">Busque por um t\xEDtulo (ex: <b>naruto</b>, <b>one piece</b>) nos sites cadastrados.</div>`;
      return;
    }
    const token = ++exploreToken;
    $("#grid").innerHTML = `<div class="empty">Procurando \u201C${esc(q)}\u201D nos servidores\u2026</div>`;
    try {
      const data = yield api("/api/discover?q=" + encodeURIComponent(q));
      if (token !== exploreToken) return;
      store.set("hosts", data.hosts || []);
      $("#resultCount").textContent = `${data.results.length} resultado(s)`;
      $("#grid").innerHTML = data.results.map((r) => {
        const src = imgUrl(r.cover, r.host);
        const img = src ? `<img src="${esc(src)}" alt="" loading="lazy" onerror="this.style.display='none'">` : `<div class="poster-fallback">${esc((r.title || "").slice(0, 2).toUpperCase())}</div>`;
        return `<article class="card explore-card">
        <div class="poster">${img}<span class="badge">${r.category === "movie" ? "FILME" : "S\xC9RIE"}</span></div>
        <h3>${esc(r.title)}</h3>
        <p>${esc(r.host)}${r.episodes ? " \xB7 " + r.episodes + " eps" : ""}</p>
        <button class="btn addbtn ${r.inLibrary ? "done" : ""}" onclick="${r.inLibrary ? `openLibraryByParam('${js(r.param)}','${js(r.host)}')` : `pendingLink='${js(r.url)}';addPendingLink()`}">
          ${r.inLibrary ? "\u2713 Na biblioteca" : "+ Adicionar"}
        </button>
      </article>`;
      }).join("") || `<div class="empty">Nada encontrado. Abra a busca dos sites em outra aba e cole o link do t\xEDtulo em <b>\u{1F517} Links</b>.</div>`;
    } catch (e) {
      if (token !== exploreToken) return;
      $("#grid").innerHTML = `<div class="empty">Erro na busca: ${esc(e.message)}</div>`;
    }
  });
}
function openSiteSearch(host) {
  window.open("https://" + host + "/pt/search?keyword=" + encodeURIComponent(ui.query.trim()), "_blank");
}
function openLibraryByParam(param, host) {
  const item = library.find((i) => {
    if (i.param === param && i.host === host) return true;
    return (i.seasons || []).some((s) => (s.param === param && ((s.host || i.host) === host)) || (s.alts || []).some((a) => a.param === param && ((a.host || s.host || i.host) === host)));
  });
  if (item) openDetail(item.id);
}
function addPendingLink() {
  return __async(this, null, function* () {
    if (!pendingLink) return;
    const url = pendingLink;
    pendingLink = null;
    toast("Adicionando \xE0 biblioteca\u2026");
    try {
      yield apiPost("/api/links/append", { links: [url] });
      yield loadLibrary(true);
      toast("Adicionado! J\xE1 est\xE1 na sua biblioteca.");
    } catch (e) {
      toast("Erro: " + e.message);
    }
  });
}
function apiPost(_0) {
  return __async(this, arguments, function* (path, body = {}) {
    return api(path, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body)
    });
  });
}
function renderProfileButton() {
  const b = $("#profileBtn");
  if (b) b.textContent = "\u{1F464} " + userName() + " \u25BE";
  applyAdminVisibility();
}
function renderProfileMenu() {
  const box = $("#profileMenu");
  if (!box) return;
  if (!me) {
    box.innerHTML = '<button id="menuLogin">\u27A1\uFE0F Entrar</button>';
    return;
  }
  box.innerHTML = `
    <div class="muted small" style="padding:8px 12px">Logado como <b>${esc(userName())}</b>${isAdmin() ? " \xB7 admin" : ""}</div>
    <button id="menuChangePass">\u{1F511} Trocar senha</button>
    ${isAdmin() ? '<button id="menuAdmin">\u2699 Administra\xE7\xE3o</button>' : ""}
    <button id="menuLogout">\u{1F6AA} Sair</button>`;
}
function showLogin(msg = "", neutral = false) {
  const modal = $("#loginModal");
  if (modal) modal.classList.add("open");
  document.body.classList.add("logged-out");
  document.body.style.overflow = "hidden";
  const rememberEl = $("#rememberMe");
  if (rememberEl) rememberEl.checked = store.get("rememberMe", true);
  const errorEl = $("#loginError");
  if (errorEl) {
    errorEl.classList.toggle("neutral", !!neutral);
    errorEl.textContent = msg || "";
  }
  setTimeout(() => {
    const user = $("#loginUser");
    if (user) user.focus();
  }, 50);
}
function hideLogin() {
  const modal = $("#loginModal");
  if (modal) modal.classList.remove("open");
  document.body.classList.remove("logged-out");
  document.body.style.overflow = "";
  $("#loginError").textContent = "";
}
function doLogin(e) {
  return __async(this, null, function* () {
    e.preventDefault();
    const error = $("#loginError");
    error.classList.remove("neutral");
    error.textContent = "";
    const username = $("#loginUser").value.trim();
    const password = $("#loginPass").value;
    if (!username || !password) {
      error.textContent = "Digite seu usuário e sua senha.";
      return;
    }
    const btn = $("#loginForm button[type=submit]");
    btn.disabled = true;
    try {
      yield api("/api/auth/csrf", { method: "POST" });
      const rememberEl = $("#rememberMe");
      const remember = rememberEl ? !!rememberEl.checked : true;
      store.set("rememberMe", remember);
      const d = yield apiPost("/api/login", {
        username: username,
        password: password,
        remember
      });
      me = Object.assign({}, d.user, { csrf: d.csrf || csrfToken() });
      $("#loginPass").value = "";
      hideLogin();
      renderProfileButton();
      yield loadState();
      yield loadLibrary();
      render();
      toast("Bem-vindo, " + userName() + "!");
    } catch (err) {
      error.textContent = err.message || "N\xE3o foi poss\xEDvel entrar.";
    } finally {
      btn.disabled = false;
    }
  });
}
function doLogout() {
  return __async(this, null, function* () {
    const profileMenu = $("#profileMenu");
    if (profileMenu) profileMenu.classList.remove("open");
    if (state.player) state.player.pause();
    try {
      if (state.saveNow) yield state.saveNow(true);
    } catch (e) {
    }
    if ($("#player").classList.contains("open")) closePlayer(true);
    try {
      yield apiPost("/api/logout");
    } catch (e) {
    }
    me = null;
    appState = { progress: {}, favorites: [] };
    library = [];
    renderProfileButton();
    showLogin("Sess\xE3o encerrada.", true);
  });
}
function changePassword() {
  return __async(this, null, function* () {
    const profileMenu = $("#profileMenu");
    if (profileMenu) profileMenu.classList.remove("open");
    const current = prompt("Senha atual:");
    if (current === null) return;
    const next = prompt("Nova senha (m\xEDnimo de 10 caracteres):");
    if (next === null) return;
    try {
      yield apiPost("/api/account/password", { current, new: next });
      me = null;
      appState = { progress: {}, favorites: [] };
      library = [];
      renderProfileButton();
      showLogin("Senha alterada. Entre novamente em todos os aparelhos.", true);
    } catch (e) {
      toast("Erro: " + e.message);
    }
  });
}
function openAdmin() {
  return __async(this, null, function* () {
    const profileMenu = $("#profileMenu");
    if (profileMenu) profileMenu.classList.remove("open");
    $("#adminModal").classList.add("open");
    document.body.style.overflow = "hidden";
    yield loadAdminPanel();
  });
}
function closeAdmin() {
  const adminModal = $("#adminModal");
  if (adminModal) adminModal.classList.remove("open");
  document.body.style.overflow = "";
}
function loadAdminPanel() {
  return __async(this, null, function* () {
    try {
      const [status, users] = yield Promise.all([
        api("/api/admin/status"),
        api("/api/admin/users")
      ]);
      $("#adminStatus").textContent = `${status.users} conta(s) \xB7 ${status.sessions} sess\xE3o(\xF5es) \xB7 ${status.links} link(s) \xB7 ${status.items} t\xEDtulo(s)`;
      $("#adminUsers").innerHTML = (users.users || []).map((u) => `
      <div class="admin-user">
        <b>${esc(u.name)}</b><span class="user-role">${u.role === "admin" ? "ADMIN" : "CONVIDADO"}</span>
        ${u.disabled ? '<span class="user-role">BLOQUEADO</span>' : ""}
        <button class="btn" data-action="toggle" data-id="${esc(u.id)}">${u.disabled ? "Desbloquear" : "Bloquear"}</button>
        <button class="btn" data-action="password" data-id="${esc(u.id)}">Nova senha</button>
        <button class="btn" data-action="role" data-id="${esc(u.id)}">${u.role === "admin" ? "Tornar convidado" : "Tornar admin"}</button>
      </div>`).join("") || '<div class="muted">Nenhuma conta.</div>';
    } catch (e) {
      $("#adminUsers").textContent = "Erro: " + e.message;
    }
  });
}
function createUser(e) {
  return __async(this, null, function* () {
    e.preventDefault();
    try {
      yield apiPost("/api/admin/users", {
        id: $("#newUserId").value.trim(),
        name: $("#newUserName").value.trim(),
        password: $("#newUserPass").value,
        role: $("#newUserRole").value
      });
      $("#createUserForm").reset();
      toast("Conta criada.");
      yield loadAdminPanel();
    } catch (err) {
      toast("Erro: " + err.message);
    }
  });
}
function adminAction(e) {
  return __async(this, null, function* () {
    const btn = e.target.closest("button[data-action]");
    if (!btn) return;
    const id = btn.dataset.id;
    const action = btn.dataset.action;
    try {
      if (action === "toggle") {
        const users = (yield api("/api/admin/users")).users || [];
        const target = users.find((u) => u.id === id);
        yield apiPost("/api/admin/users/state", { id, disabled: !target.disabled });
      } else if (action === "password") {
        const password = prompt("Nova senha para " + id + " (m\xEDn. 10 caracteres):");
        if (password === null) return;
        yield apiPost("/api/admin/users/password", { id, password });
      } else if (action === "role") {
        const users = (yield api("/api/admin/users")).users || [];
        const target = users.find((u) => u.id === id);
        yield apiPost("/api/admin/users/role", {
          id,
          role: target.role === "admin" ? "guest" : "admin"
        });
      }
      yield loadAdminPanel();
      toast("Usu\xE1rio atualizado.");
    } catch (err) {
      toast("Erro: " + err.message);
    }
  });
}
function openLinks() {
  return __async(this, null, function* () {
    $("#linksModal").classList.add("open");
    document.body.style.overflow = "hidden";
    $("#quickLink").value = "";
    $("#quickAddHint").textContent = "Cole um link /detail/ e aperte Enter ou \u201CAdicionar\u201D. Ele entra no cat\xE1logo compartilhado na hora.";
    $("#linksFullEditor").classList.toggle("hide", !isAdmin());
    if (!isAdmin()) {
      $("#linksText").value = "";
      setTimeout(() => $("#quickLink").focus(), 50);
      return;
    }
    $("#linksText").value = "Carregando\u2026";
    try {
      const data = yield api("/api/links");
      $("#linksText").value = data.links.join("\n");
    } catch (e) {
      $("#linksText").value = "";
      toast("Erro ao ler links: " + e.message);
    }
    setTimeout(() => $("#quickLink").focus(), 50);
  });
}
function closeLinks() {
  $("#linksModal").classList.remove("open");
  document.body.style.overflow = "";
}
function saveLinks() {
  return __async(this, null, function* () {
    const text = $("#linksText").value.trim();
    try {
      const data = yield apiPost("/api/links", { text });
      $("#linksModal").classList.remove("open");
      document.body.style.overflow = "";
      store.set("hosts", [...new Set(data.links.map((u) => new URL(u).host))]);
      yield loadLibrary(true);
      toast(data.links.length + " link(s) salvos. Biblioteca atualizada!");
    } catch (e) {
      toast("Erro: " + e.message);
    }
  });
}
function quickAddLink() {
  return __async(this, null, function* () {
    const input = $("#quickLink");
    const text = input.value.trim();
    if (!text) {
      toast("Cole um link primeiro");
      input.focus();
      return;
    }
    const btn = $("#quickAddBtn");
    const label = btn.textContent;
    btn.disabled = true;
    btn.textContent = "Adicionando\u2026";
    try {
      const data = yield apiPost("/api/links/append", { links: [text] });
      input.value = "";
      if (isAdmin() && Array.isArray(data.links)) $("#linksText").value = data.links.join("\n");
      const hosts = Array.isArray(data.hosts) ? data.hosts : Array.isArray(data.links) ? [...new Set(data.links.map((u) => new URL(u).host))] : store.get("hosts", []);
      const count = Number.isInteger(data.count) ? data.count : hosts.length;
      $("#quickAddHint").textContent = `Adicionado! Agora \xE9 ${count} link(s). Pode colar o pr\xF3ximo.`;
      store.set("hosts", hosts);
      yield loadLibrary(true);
      toast("Link adicionado. Biblioteca atualizada!");
      input.focus();
    } catch (e) {
      toast("Erro: " + e.message);
      input.focus();
    } finally {
      btn.disabled = false;
      btn.textContent = label;
    }
  });
}
function allProgressFor(item) {
  const ps = Object.keys(appState.progress).map((key) => appState.progress[key]);
  const ids = item.ids && item.ids.length ? item.ids : [item.id];
  return ps.filter((p) => p.itemId === item.id || p.parentId === item.id || ids.indexOf(p.itemId) >= 0 || ids.indexOf(p.parentId) >= 0);
}
function toggleFav(id) {
  const favs = [...appState.favorites];
  const i = favs.indexOf(id);
  if (i >= 0) favs.splice(i, 1);
  else favs.push(id);
  saveFavorites(favs).catch(() => {
    renderGrid();
    toast("N\xE3o foi poss\xEDvel salvar o favorito.");
  });
  renderGrid();
}
function removeProgress(key) {
  return __async(this, null, function* () {
    try {
      yield removeStateEntry(key);
      render();
      toast("Progresso removido");
    } catch (e) {
      toast("Erro: " + e.message);
    }
  });
}
function updateNav() {
  $$(".tab").forEach((t) => t.classList.toggle("active", t.dataset.tab === ui.tab));
  $("#search").value = ui.query;
  updateSearchClear();
}
let detailItem = null;
let currentDetailId = null;
function updateDetailPlayButton(item, sp) {
  const btn = $("#detailPlayBtn");
  if (!btn || !item) return;
  const season = seasonOf(item, sp) || (item.seasons || [])[0] || { param: item.param, name: "Temporada 1" };
  const progs = allProgressFor(item).filter((p) => p.seasonParam === sp).sort((a, b) => (b.updated || 0) - (a.updated || 0));
  const prog = progs.length ? progs[0] : null;
  const ep = prog && prog.ep || 1;
  btn.setAttribute("onclick", `play('${js(item.id)}',${ep},'${js(sp)}')`);
  btn.textContent = item.category === "movie" ? "▶ Assistir filme" : prog ? `▶ Continuar ${season.name} · Ep ${prog.ep}` : `▶ Assistir ${season.name} · Episódio 1`;
}
function openDetail(id, preferredParam) {
  return __async(this, null, function* () {
    yield loadState();
    const item = findLibraryItem(id);
    if (!item) return;
    detailItem = item;
    currentDetailId = item.id;
    const seasons = item.seasons && item.seasons.length ? item.seasons.filter((s) => s.episodes > 0) : [];
    const usable = seasons.length ? seasons : [{ param: item.param, name: "Temporada 1", episodes: item.totalEpisodes || 1, active: true }];
    const favs = appState.favorites;
    const resumeAll = allProgressFor(item).sort((a, b) => (b.updated || 0) - (a.updated || 0))[0];
    const hasPreferred = preferredParam && usable.some((s) => s.param === preferredParam);
    const resume = hasPreferred ? (resumeAll && resumeAll.seasonParam === preferredParam ? resumeAll : null) : resumeAll;
    const resumeEp = resume && resume.ep || 1;
    const resumeParam = hasPreferred ? preferredParam : (resume && resume.seasonParam || usable[0].param);
    const resumeSeason = usable.find((s) => s.param === resumeParam) || usable[0];
    const resumeSeasonName = resumeSeason ? resumeSeason.name : "Temporada 1";
    $("#detailBody").innerHTML = `
    <div class="detail-hero" style="--bg:url('${esc(imgUrl(item.backdrop || item.cover || "", item.host))}')">
      <div class="detail-poster">${posterHtml(item, true)}</div>
      <div class="detail-text">
        <span class="pill">${item.category === "movie" ? "FILME" : item.anime ? "ANIME" : "S\xC9RIE"} ${(item.langs || []).some((l) => normalizeSearchText(l) === "pt" || normalizeSearchText(l) === "pt-br") ? " \xB7 🇧🇷 Áudio PT" : (item.langs && item.langs.length ? " \xB7 " + esc(item.langs.join(" \xB7 ")) : "")}</span>
        <h1>${esc(titleOf(item))}</h1>
        ${item.description ? `<p class="desc">${esc(item.description)}</p>` : ""}
        <div class="detail-actions">
          <button class="btn primary" id="detailPlayBtn" onclick="play('${js(item.id)}', ${resumeEp}, '${js(resumeParam)}')">\u25B6 ${resume ? "Continuar " + esc(resumeSeasonName) + " · Ep " + resume.ep : item.category === "movie" ? "Assistir filme" : "Assistir " + esc(resumeSeasonName) + " · Episódio 1"}</button>
          <button class="btn" onclick="toggleFav('${js(item.id)}');if(currentDetailId)openDetail(currentDetailId);else renderGrid()">${favs.includes(item.id) ? "\u2665 Nos favoritos" : "\u2661 Favoritar"}</button>
        </div>
        <div class="server-note">${item.category === "movie" ? "Filme" : seasonCountText(item)}${item.year ? " \xB7 " + esc(item.year) : ""}</div>
      </div>
    </div>
    <div class="season-tabs">
      ${item.category === "movie" || usable.length < 2 ? "" : usable.map((s, idx) => `<button class="st ${s.param === resumeParam ? "active" : ""}" title="${esc(s.name)}" onclick="loadEpisodes('${js(item.id)}','${js(s.param)}',this)">${esc(s.name)}</button>`).join("")}
    </div>
    <div class="episodes" id="episodeList"><div class="muted">Carregando epis\xF3dios\u2026</div></div>`;
    fixCachedCovers($("#detailBody"));
    $("#detail").classList.add("open");
    document.body.style.overflow = "hidden";
    const initial = resumeParam;
    ui.seasonParam = initial;
    loadEpisodes(item.id, initial, null);
  });
}
function closeDetail() {
  $("#detail").classList.remove("open");
  document.body.style.overflow = "";
}
function loadEpisodes(id, sp, btn) {
  return __async(this, null, function* () {
    const item = findLibraryItem(id);
    ui.seasonParam = sp;
    if (btn) {
      $$(".st").forEach((b) => b.classList.remove("active"));
      btn.classList.add("active");
    }
    updateDetailPlayButton(item, sp);
    const list = $("#episodeList");
    if (item.category === "movie") { list.innerHTML = ""; return; }
    list.innerHTML = '<div class="muted">Carregando epis\xF3dios\u2026</div>';
    try {
      const season = (item.seasons || []).find((x) => x.param === sp);
      const seasonHost = season && season.host || item.host;
      const data = yield api(`/api/episodes?host=${encodeURIComponent(seasonHost)}&param=${encodeURIComponent(sp)}`);
      const count = season && season.episodes || item.totalEpisodes || 1;
      const shown = data.episodes.length ? data.episodes : Array.from({ length: Math.min(count, 500) }, (_, i) => ({ number: i + 1, title: item.category === "movie" ? "Filme completo" : "Epis\xF3dio " + (i + 1) }));
      list.innerHTML = shown.map((e) => {
        const p = pctForKey(progressKey(item.id, sp, e.number));
        const done = p && p.time > 5 && p.duration ? Math.min(100, Math.round(p.time / p.duration * 100)) : 0;
        return `<button class="ep ${p && done >= 95 ? "watched" : ""}" onclick="play('${js(item.id)}',${e.number},'${js(sp)}')">
        <span class="epnum">${e.number}</span>
        <span class="eptitle">${esc(e.title || "Epis\xF3dio " + e.number)}</span>
        ${done >= 95 ? '<span class="watched-mark">✓ assistido</span>' : (done ? `<span class="epbar"><i style="width:${done}%"></i></span><span class="eppct">${done}%</span>` : "")}
        <span class="epplay">\u25B6</span>
      </button>`;
      }).join("");
    } catch (e) {
      list.innerHTML = `<div class="empty">Erro ao carregar: ${esc(e.message)}</div>`;
    }
  });
}
function destroyHls() {
  if (state.hls) {
    try {
      state.hls.destroy();
    } catch (e) {
    }
    state.hls = null;
  }
}
function attachStream(v, url) {
  destroyHls();
  try {
    v.pause();
    v.removeAttribute("src");
    v.load();
  } catch (e) {
  }
  try {
    if (window.Hls && window.Hls.isSupported && window.Hls.isSupported()) {
      const hls = new window.Hls({ enableWorker: false, lowLatencyMode: false });
      hls.on(window.Hls.Events.ERROR, function(event, data) {
        if (!data || !data.fatal) return;
        destroyHls();
        try {
          v.src = url;
        } catch (e) {
        }
      });
      hls.loadSource(url);
      hls.attachMedia(v);
      state.hls = hls;
      return;
    }
  } catch (e) {
    state.hls = null;
  }
  v.src = url;
}
function play(id, ep, sp) {
  return __async(this, null, function* () {
    yield loadState();
    const item = findLibraryItem(id);
    if (!item) return;
    if (state.player && $("#player").classList.contains("open")) {
      state.player._lyClosing = true;
      state.player.pause();
      destroyHls();
      state.player.src = "";
      state.player.load();
    }
    state.closingPlayer = false;
    closeDetail();
    $("#player").classList.add("open");
    document.body.style.overflow = "hidden";
    const resumeEarly = appState.progress[progressKey(item.id, sp, ep)];
    const resumeText = resumeEarly && resumeEarly.time > 5 ? ` \xB7 Voltando de ${fmtTime(resumeEarly.time)}` : "";
    $("#videoWrap").innerHTML = `<div class="loader"><span class="spinner" aria-hidden="true"></span>Carregando…${resumeText}</div>`;
    $("#playerTitle").textContent = titleOf(item) + (item.category === "movie" ? "" : ` \u2022 Ep ${ep}`);
    const seasonInfo = seasonOf(item, sp);
    const playHost = seasonInfo && seasonInfo.host || item.host;
    $("#playerSub").textContent = seasonInfo && seasonInfo.name || "";
    state.item = item;
    state.ep = ep;
    state.seasonParam = sp;
    const sideBox = $("#sideList");
    if (sideBox) sideBox.innerHTML = '<div class="muted" style="padding:14px">Carregando episódios…</div>';
    try {
      const isMovie = item.category === "movie" ? "&movie=1" : "";
      const data = yield api(`/api/play?host=${encodeURIComponent(playHost)}&param=${encodeURIComponent(sp)}&ep=${ep}${isMovie}`);
      if (!data.sources || !data.sources.length) throw new Error("Nenhuma fonte de v\xEDdeo encontrada");
      state.sources = data.sources;
      state.subtitles = data.subtitles || [];
      state.subtitles.sort((a, b) => a.lang === "pt" ? -1 : b.lang === "pt" ? 1 : 0);
      if (!state.subtitle && state.subtitles.some((s) => s.lang === "pt")) {
        state.subtitle = state.subtitles.find((s) => s.lang === "pt").label;
      }
      const epsData = yield api(`/api/episodes?host=${encodeURIComponent(playHost)}&param=${encodeURIComponent(sp)}`).catch(() => ({ episodes: [] }));
      const seasonData = (item.seasons || []).find((s) => s.param === sp);
      let count = seasonData && seasonData.episodes || item.totalEpisodes || 1;
      if (isMovie) count = 1;
      state.episodes = epsData.episodes.length ? epsData.episodes : Array.from({ length: count }, (_, i) => ({ number: i + 1, title: isMovie ? "Filme completo" : "Epis\xF3dio " + (i + 1) }));
      state.seasons = epsData.seasons || item.seasons || [];
      renderPlayerList();
      const savedQ = store.get("quality", null);
      state.quality = state.sources.some((s) => s.label === savedQ) ? savedQ : state.sources[0].label;
      $("#videoWrap").innerHTML = `<video id="video" playsinline controls controlsList="nofullscreen"></video>
      <button class="video-next" id="videoNext" title="Pular cr\xE9ditos (N)" onclick="nextEpisode()">\u23ED Pr\xF3ximo <small></small></button>
      <div class="player-loading" id="playerLoading"><span class="spinner" aria-hidden="true"></span>Carregando…</div>`;
      const v = $("#video");
      state.player = v;
      attachStream(v, "/media?url=" + encodeURIComponent(state.sources.find((s) => s.label === state.quality).url) + "&host=" + encodeURIComponent(playHost));
      setupSubtitles(v);
      setupProgress(v);
      setupFloatingNext(v);
      loadSelects();
      const resume = appState.progress[progressKey(item.id, sp, ep)];
      if (resume && resume.time > 0 && resume.time < resume.duration * 0.98) {
        v.addEventListener("loadedmetadata", () => {
          v.currentTime = resume.time;
          toast("Voltou de " + fmtTime(resume.time));
        }, { once: true });
      }
      v.addEventListener("ended", () => {
        if (store.get("autoNext", true)) nextEpisode();
      });
      v.addEventListener("loadedmetadata", () => {
        if (v.paused) v.play().catch(() => {
        });
      }, { once: true });
      v.addEventListener("loadedmetadata", () => {
        const loadingEl = $("#playerLoading");
        if (loadingEl) loadingEl.remove();
      }, { once: true });
      v.addEventListener("error", () => {
        if (v._lyClosing || state.closingPlayer || state.player !== v) return;
        const loadingEl = $("#playerLoading");
        if (loadingEl) loadingEl.remove();
        toast("Não consegui carregar. Tente de novo.");
      });
      syncPlayerLayout();
      yield v.play().catch(() => {
      });
    } catch (e) {
      $("#videoWrap").innerHTML = `<div class="empty">Não consegui carregar. Tente de novo.<br><button class="btn" onclick="play('${js(item.id)}',${ep},'${js(sp)}')">Tentar novamente</button></div>`;
    }
  });
}
function syncPlayerLayout() {
  const player = $("#player");
  const head = player ? player.querySelector(".player-head") : null;
  const h = head && head.offsetHeight || 57;
  document.documentElement.style.setProperty("--player-head-h", h + "px");
}
function saveWatched() {
  const v = state.player;
  if (!state.item || !v || !isFinite(v.duration) || v.duration < 1) return Promise.resolve();
  return saveProgressEntry(progressKey(state.item.id, state.seasonParam, state.ep), {
    itemId: state.item.id,
    parentId: state.item.parentId || null,
    seasonParam: state.seasonParam,
    ep: state.ep,
    time: v.duration,
    duration: v.duration,
    updated: Date.now(),
    title: titleOf(state.item)
  });
}
function goEpisode(delta) {
  return __async(this, null, function* () {
    if (!state.item || !$("#player").classList.contains("open")) return;
    const ep = Number(state.ep) + delta;
    let targetEp = ep, targetSp = state.seasonParam;
    if (!(state.episodes || []).some((e) => Number(e.number) === ep)) {
      const seasons = (state.seasons || []).filter((s) => Number(s.episodes) > 0 || s.param === state.seasonParam);
      const idx = seasons.findIndex((s) => s.param === state.seasonParam);
      const other = seasons[idx + delta];
      if (!other) {
        toast(delta > 0 ? "\xDAltimo epis\xF3dio" : "Primeiro epis\xF3dio");
        return;
      }
      targetSp = other.param;
      targetEp = delta > 0 ? 1 : Number(other.episodes) || 1;
    }
    try {
      if (delta > 0) yield saveWatched();
      else if (state.saveNow) yield state.saveNow(true);
    } catch (e) {
    }
    toast(delta > 0 ? "Pr\xF3ximo epis\xF3dio\u2026" : "Epis\xF3dio anterior");
    yield play(state.item.id, targetEp, targetSp);
  });
}
function nextEpisode() {
  return goEpisode(1);
}
function prevEpisode() {
  return goEpisode(-1);
}
function setupFloatingNext(v) {
  const btn = $("#videoNext");
  if (!btn) return;
  const update = () => {
    const left = v.duration - v.currentTime;
    const isMovie = !!(state.item && state.item.category === "movie");
    const show = !isMovie && isFinite(left) && left > 0 && left <= 120;
    btn.classList.toggle("show", show);
    if (show) btn.querySelector("small").textContent = Math.ceil(left) + "s";
  };
  v.addEventListener("timeupdate", update);
  v.addEventListener("seeked", update);
  v.addEventListener("loadedmetadata", update);
  v.addEventListener("ended", () => btn.classList.remove("show"));
  update();
}
function toggleFullscreen() {
  if (document.fullscreenElement) {
    if (document.exitFullscreen) document.exitFullscreen();
    return;
  }
  const wrap = $("#videoWrap");
  if (wrap && wrap.requestFullscreen) {
    wrap.requestFullscreen().catch(function() {
      if (state.player && state.player.requestFullscreen) state.player.requestFullscreen();
    });
  } else if (state.player && state.player.requestFullscreen) {
    state.player.requestFullscreen();
  }
}
function setupSubtitles(v) {
  v.querySelectorAll("track").forEach((t) => t.remove());
  state.subtitles.forEach((s) => {
    const track = document.createElement("track");
    track.kind = "subtitles";
    track.label = s.label;
    track.srclang = s.lang;
    track.src = "/media?url=" + encodeURIComponent(s.url) + "&host=" + encodeURIComponent(state.item.host);
    v.appendChild(track);
  });
  if (state.subtitleHandler) v.removeEventListener("loadedmetadata", state.subtitleHandler);
  state.subtitleHandler = () => applySubtitlePreference(v);
  v.addEventListener("loadedmetadata", state.subtitleHandler);
  applySubtitlePreference(v);
}
function applySubtitlePreference(v) {
  const pref = store.get("subtitle", null);
  const ptTrack = state.subtitles.find((s) => s.lang === "pt");
  const wanted = pref === null ? ptTrack && ptTrack.label || "" : pref;
  Array.prototype.forEach.call(v.textTracks, (t) => {
    t.mode = "disabled";
  });
  if (wanted) {
    const tracks = Array.prototype.slice.call(v.textTracks);
    const t = tracks.find((t2) => t2.label === wanted || t2.language === wanted);
    if (t) {
      t.mode = "showing";
      state.subtitle = wanted;
    }
  }
}
function setupProgress(v) {
  const key = progressKey(state.item.id, state.seasonParam, state.ep);
  state.lastSaved = 0;
  const entry = () => ({
    itemId: state.item.id,
    parentId: state.item.parentId || null,
    seasonParam: state.seasonParam,
    ep: state.ep,
    time: v.currentTime,
    duration: v.duration,
    updated: Date.now(),
    title: titleOf(state.item)
  });
  const save = (force = false) => {
    if (!v || !isFinite(v.duration) || v.duration < 1) return;
    const now = Date.now();
    if (!force && now - state.lastSaved < 4e3) return;
    state.lastSaved = now;
    return saveProgressEntry(key, entry());
  };
  state.saveNow = save;
  v.addEventListener("timeupdate", () => save().catch(() => {
  }));
  v.addEventListener("pause", () => save(true).catch(() => {
  }));
  v.addEventListener("seeked", () => save(true).catch(() => {
  }));
  const bye = () => {
    if (v && isFinite(v.duration) && v.duration >= 1) {
      beaconState({ progress: { [key]: entry() } });
    }
  };
  window.removeEventListener("beforeunload", state.unloadHandler);
  state.unloadHandler = bye;
  window.addEventListener("beforeunload", bye);
  document.removeEventListener("visibilitychange", state.visHandler);
  state.visHandler = () => {
    if (document.hidden) bye();
  };
  document.addEventListener("visibilitychange", state.visHandler);
  const playerClick = (e) => {
    if (e.target.id === "player") closePlayer(false);
  };
  if (state.playerClickHandler) {
    $("#player").removeEventListener("click", state.playerClickHandler);
  }
  state.playerClickHandler = playerClick;
  $("#player").addEventListener("click", playerClick);
}
function closePlayer(saveOnly = false) {
  state.closingPlayer = true;
  if (state.player) state.player._lyClosing = true;
  if (!saveOnly && state.saveNow) state.saveNow(true).catch(() => {
  });
  if (state.player) {
    state.player.pause();
    destroyHls();
    state.player.src = "";
    state.player.load();
  }
  window.removeEventListener("beforeunload", state.unloadHandler);
  document.removeEventListener("visibilitychange", state.visHandler);
  if (state.playerClickHandler) {
    $("#player").removeEventListener("click", state.playerClickHandler);
  }
  if (state.player && state.subtitleHandler) {
    state.player.removeEventListener("loadedmetadata", state.subtitleHandler);
  }
  state.unloadHandler = null;
  state.visHandler = null;
  state.playerClickHandler = null;
  state.subtitleHandler = null;
  state.saveNow = null;
  state.player = null;
  $("#player").classList.remove("open");
  document.body.style.overflow = "";
  renderContinue();
  renderGrid();
}
function loadSelects() {
  $("#qualitySel").innerHTML = state.sources.map((s) => `<option value="${esc(s.label)}" ${s.label === state.quality ? "selected" : ""}>${esc(s.label)}</option>`).join("");
  if ($("#qualitySel").selectedIndex < 0) $("#qualitySel").selectedIndex = 0;
  $("#subSel").innerHTML = '<option value="">Desligadas</option>' + state.subtitles.map((s) => `<option value="${esc(s.label)}" ${s.label === state.subtitle ? "selected" : ""}>${esc(s.label)}</option>`).join("");
  $("#autoNext").checked = store.get("autoNext", true);
}
function setQuality(val) {
  const v = state.player;
  if (!v) return;
  const at = v.currentTime || 0;
  const playing = !v.paused;
  state.quality = val;
  store.set("quality", val);
  const seasonInfo = seasonOf(state.item, state.seasonParam);
  const qHost = seasonInfo && seasonInfo.host || state.item.host;
  attachStream(v, "/media?url=" + encodeURIComponent(state.sources.find((s) => s.label === val).url) + "&host=" + encodeURIComponent(qHost));
  setupSubtitles(v);
  v.addEventListener("loadedmetadata", () => {
    v.currentTime = at;
    if (playing) v.play();
  }, { once: true });
  toast("Qualidade: " + val);
}
function setSubtitle(val) {
  state.subtitle = val;
  store.set("subtitle", val);
  if (state.player) applySubtitlePreference(state.player);
}
function renderPlayerList() {
  const box = $("#sideList");
  const seasons = state.seasons.filter((s) => s.episodes > 0 || s.param === state.seasonParam);
  if (!seasons.length) seasons.push({ name: "Temporada 1", param: state.seasonParam });
  box.innerHTML = `<div class="side-head">
      <select id="sideSeason" onchange="switchSeason(this.value)">
        ${seasons.map((s) => `<option value="${esc(s.param)}" ${s.param === state.seasonParam ? "selected" : ""}>${esc(s.name)}</option>`).join("")}
      </select>
      <label class="autonext"><input type="checkbox" id="autoNext" onchange="store.set('autoNext',this.checked)" checked> Próximo episódio automático</label>
    </div>
    <div class="episodes side">${state.episodes.map((e) => {
      const prog = pctForKey(progressKey(state.item.id, state.seasonParam, e.number));
      const done = prog && prog.time > 5 && prog.duration ? Math.min(100, Math.round(prog.time / prog.duration * 100)) : 0;
      return `<button class="ep ${e.number === state.ep ? "active" : ""} ${done >= 95 ? "watched" : ""}" onclick="play('${js(state.item.id)}',${e.number},'${js(state.seasonParam)}')">
        <span class="epnum">${e.number}</span><span class="eptitle">${esc(e.title || "Epis\xF3dio " + e.number)}</span>${done >= 95 ? '<span class="watched-mark">✓ assistido</span>' : (done ? `<span class="eppct">${done}%</span>` : "")}<span class="epplay">\u25B6</span>
      </button>`;
    }).join("")}</div>`;
  const cb = $("#autoNext");
  if (cb) cb.checked = store.get("autoNext", true);
}
function switchSeason(sp) {
  return __async(this, null, function* () {
    const item = state.item;
    const season = (state.item.seasons || []).find((s) => s.param === sp);
    const seasonHost = season && season.host || item.host;
    const d = yield api(`/api/episodes?host=${encodeURIComponent(seasonHost)}&param=${encodeURIComponent(sp)}`);
    state.seasonParam = sp;
    const count = season && season.episodes || 1;
    state.episodes = d.episodes.length ? d.episodes : Array.from({ length: Math.min(count, 500) }, (_, i) => ({ number: i + 1, title: "Epis\xF3dio " + (i + 1) }));
    renderPlayerList();
  });
}
let toastTimer;
function toast(msg) {
  const t = $("#toast");
  t.textContent = msg;
  t.classList.add("show");
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => t.classList.remove("show"), 2600);
}
function bootstrap() {
  return __async(this, null, function* () {
    try {
      const d = yield api("/api/auth/me");
      me = Object.assign({}, d.user, { csrf: d.csrf || csrfToken() });
    } catch (e) {
      me = null;
    }
    renderProfileButton();
    if (!me) {
      $("#loading").textContent = "Entre na sua conta para carregar a biblioteca.";
      showLogin();
      return;
    }
    hideLogin();
    yield loadState();
    yield loadLibrary();
  });
}
document.addEventListener("DOMContentLoaded", () => {
  renderProfileButton();
  $("#profileBtn").onclick = (e) => {
    e.stopPropagation();
    renderProfileMenu();
    $("#profileMenu").classList.toggle("open");
  };
  $("#profileMenu").addEventListener("click", (e) => {
    const b = e.target.closest("button");
    if (!b) return;
    $("#profileMenu").classList.remove("open");
    if (b.id === "menuLogin") showLogin();
    if (b.id === "menuChangePass") changePassword();
    if (b.id === "menuAdmin") openAdmin();
    if (b.id === "menuLogout") doLogout();
  });
  document.addEventListener("click", (e) => {
    if (!e.target.closest(".profile-wrap")) $("#profileMenu").classList.remove("open");
  });
  $("#loginForm").addEventListener("submit", doLogin);
  $("#togglePass").onclick = (e) => {
    const input = $("#loginPass");
    const show = input.type === "password";
    input.type = show ? "text" : "password";
    e.currentTarget.textContent = show ? "Ocultar" : "Mostrar";
  };
  $("#closeAdmin").onclick = closeAdmin;
  $("#createUserForm").addEventListener("submit", createUser);
  $("#adminUsers").addEventListener("click", adminAction);
  $$(".tab").forEach((b) => b.onclick = () => {
    if ($("#detail").classList.contains("open")) closeDetail();
    ui.tab = b.dataset.tab;
    renderContinue();
    renderGrid();
    updateNav();
  });
  let searchTimer;
  $("#search").addEventListener("input", (e) => {
    ui.query = e.target.value;
    updateSearchClear();
    clearTimeout(searchTimer);
    searchTimer = setTimeout(renderGrid, ui.tab === "explore" ? 450 : 0);
  });
  $("#searchClear").onclick = clearSearch;
  const sortSel = $("#sortSel");
  if (sortSel) {
    sortSel.value = ui.sort || "az";
    sortSel.onchange = (e) => {
      ui.sort = e.target.value;
      store.set("sort", ui.sort);
      renderGrid();
    };
  }
  const backTop = $("#backTop");
  if (backTop) {
    backTop.onclick = () => window.scrollTo(0, 0);
    window.addEventListener("scroll", () => {
      backTop.classList.toggle("hide", window.scrollY < 600);
    }, { passive: true });
  }
  $("#reloadBtn").onclick = () => {
    ui.query = "";
    loadLibrary(true);
    toast("Recarregando links.txt\u2026");
  };
  updatePtButton();
  $("#ptBtn").onclick = () => {
    filterPt = !filterPt;
    store.set("filterPt", filterPt);
    updatePtButton();
    renderGrid();
  };
  $("#mobileBtn").onclick = toggleMobileMode;
  $("#linksBtn").onclick = openLinks;
  $("#closeLinks").onclick = closeLinks;
  $("#cancelLinks").onclick = closeLinks;
  $("#saveLinks").onclick = saveLinks;
  $("#quickAddBtn").onclick = quickAddLink;
  $("#quickLink").addEventListener("keydown", (e) => {
    if (e.key === "Enter") {
      e.preventDefault();
      quickAddLink();
    }
  });
  $("#closeDetail").onclick = closeDetail;
  $("#detail").addEventListener("click", (e) => {
    if (e.target.id === "detail") closeDetail();
  });
  $("#closePlayer").onclick = () => closePlayer(false);
  $("#backPlayerBtn").onclick = () => closePlayer(false);
  $("#retryLoadBtn").onclick = () => {
    if (state.item) play(state.item.id, state.ep, state.seasonParam);
  };
  $("#prevEp").onclick = prevEpisode;
  $("#nextEp").onclick = nextEpisode;
  $("#fullscreenBtn").onclick = toggleFullscreen;
  let layoutResizeTimer;
  window.addEventListener("resize", () => {
    syncPlayerLayout();
    if (window.LYPlayLayout && window.LYPlayLayout.read()) return;
    clearTimeout(layoutResizeTimer);
    layoutResizeTimer = setTimeout(applyLayout, 120);
  });
  window.addEventListener("orientationchange", () => {
    if (window.LYPlayLayout && window.LYPlayLayout.read()) return;
    setTimeout(applyLayout, 200);
  });
  applyLayout();
  $("#qualitySel").onchange = (e) => setQuality(e.target.value);
  $("#subSel").onchange = (e) => setSubtitle(e.target.value);
  document.addEventListener("keydown", (e) => {
    if (e.key === "Escape") {
      if ($("#adminModal").classList.contains("open")) closeAdmin();
      else if ($("#player").classList.contains("open")) closePlayer(false);
      else if ($("#linksModal").classList.contains("open")) closeLinks();
      else if ($("#detail").classList.contains("open")) closeDetail();
    }
    if (!state.player || !$("#player").classList.contains("open")) return;
    if (["INPUT", "SELECT"].includes(document.activeElement.tagName)) return;
    if (e.key === "n" || e.key === "N") {
      nextEpisode();
      e.preventDefault();
    }
    if (e.key === "p" || e.key === "P") {
      prevEpisode();
      e.preventDefault();
    }
    if (e.key === "ArrowRight") {
      state.player.currentTime += 10;
      e.preventDefault();
    }
    if (e.key === "ArrowLeft") {
      state.player.currentTime -= 10;
      e.preventDefault();
    }
    if (e.key === "f" || e.key === "F") {
      toggleFullscreen();
      e.preventDefault();
    }
    if (e.key === " ") {
      state.player.paused ? state.player.play() : state.player.pause();
      e.preventDefault();
    }
  });
  bootstrap();
});
