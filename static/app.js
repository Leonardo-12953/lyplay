/* LYPlay - frontend */
const $ = (s, r = document) => r.querySelector(s);
const $$ = (s, r = document) => [...r.querySelectorAll(s)];

const store = {
  get(key, def) {
    try { return JSON.parse(localStorage.getItem('lyplay:' + key)) ?? def; }
    catch { return def; }
  },
  set(key, val) { localStorage.setItem('lyplay:' + key, JSON.stringify(val)); }
};

/* Perfis sem login: Leonardo, Yasmin e Casal. A aba guarda o perfil ativo em
   sessionStorage (cada aba pode ter um perfil); localStorage guarda so o ultimo
   usado, para abas novas heredarem. */
const DEFAULT_USERS = [
  { id: 'leonardo', name: 'Leonardo' },
  { id: 'yasmin', name: 'Yasmin' },
  { id: 'casal', name: 'Casal' }
];
let users = DEFAULT_USERS.slice();
function initialUser() {
  const urlUser = new URLSearchParams(location.search).get('user');
  const raw = urlUser || sessionStorage.getItem('lyplay:tabUser')
    || localStorage.getItem('lyplay:user') || 'leonardo';
  return users.some(u => u.id === raw) ? raw : 'leonardo';
}
let currentUser = initialUser();
sessionStorage.setItem('lyplay:tabUser', currentUser);
localStorage.setItem('lyplay:user', currentUser);

function userName(id = currentUser) {
  return users.find(u => u.id === id)?.name || 'Leonardo';
}
function withUser(path) {
  return path + (path.includes('?') ? '&' : '?') + 'user=' + encodeURIComponent(currentUser);
}

/* Progresso e favoritos ficam no SERVIDOR, separados por perfil. */
let appState = { progress: {}, favorites: [] };

async function loadState() {
  try {
    const data = await api('/api/state');
    appState = { progress: data.progress || {}, favorites: data.favorites || [] };
    await migrateLocalState();
  } catch (e) {
    appState = { progress: store.get('progress', {}), favorites: store.get('favorites', []) };
  }
}

async function migrateLocalState() {
  // O localStorage antigo pertence ao perfil original (Leonardo).
  if (currentUser !== 'leonardo' || store.get('stateMigrated', false)) return;
  const localP = store.get('progress', {}) || {};
  const localF = store.get('favorites', []) || [];
  const changes = {};
  const merged = {};
  let hasProgress = false;
  for (const [key, val] of Object.entries(localP)) {
    const atual = appState.progress[key];
    if (!atual || (val.updated || 0) > (atual.updated || 0)) {
      merged[key] = val; hasProgress = true;
    }
  }
  if (hasProgress) changes.progress = merged;
  if (localF.length && !appState.favorites.length) changes.favorites = localF;
  if (Object.keys(changes).length) {
    try {
      const data = await apiPost('/api/state', changes);
      appState = { progress: data.progress || {}, favorites: data.favorites || [] };
    } catch (e) { /* mantem o que tinha se o servidor falhar */ }
  }
  store.set('stateMigrated', true);
}

function saveProgressEntry(key, value) {
  appState.progress[key] = value;
  return apiPost('/api/state', { progress: { [key]: value } }).catch(() => {});
}

function removeStateEntry(key) {
  delete appState.progress[key];
  return apiPost('/api/state', { removeProgress: [key] }).catch(() => {});
}

function saveFavorites(favs) {
  appState.favorites = favs;
  return apiPost('/api/state', { favorites: favs }).catch(() => {});
}

function beaconState(changes) {
  try {
    navigator.sendBeacon(withUser('/api/state'),
      new Blob([JSON.stringify(changes)], { type: 'application/json' }));
  } catch (e) { /* sem beacon: o save periodico ja cobre */ }
}

let library = [];
let ui = { tab: 'home', query: '', seasonParam: null };

const state = {
  item: null, ep: 1, sources: [], subtitles: [], seasons: [], episodes: [],
  quality: null, subtitle: '', player: null, saveTimer: null, lastSaved: 0
};

function esc(s) {
  return String(s ?? '').replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
}
function fmtTime(s) {
  if (!isFinite(s) || s < 0) return '0:00';
  s = Math.floor(s);
  const h = Math.floor(s / 3600), m = Math.floor((s % 3600) / 60), sec = s % 60;
  return (h ? h + ':' : '') + String(m).padStart(h ? 2 : 1, '0') + ':' + String(sec).padStart(2, '0');
}
function pct(progress) {
  return appState.progress[progressKey(progress.itemId, progress.seasonParam, progress.ep)] || null;
}
function progressKey(itemId, seasonParam, ep) {
  return `${itemId}|${seasonParam || ''}|${ep}`;
}
function pctForKey(key) { return appState.progress[key] || null; }
function titleOf(item) { return item.title || item.rawName || 'Sem título'; }
function seasonOf(item, sp) {
  return (item.seasons || []).find(s => s.param === sp);
}

async function api(path) {
  const r = await fetch(withUser(path), { headers: { 'X-LYPlay-User': currentUser } });
  const j = await r.json();
  if (!r.ok) {
    const err = new Error(j.error || 'Erro na requisição');
    Object.assign(err, j);
    throw err;
  }
  return j;
}

/* ---------------- catálogo ---------------- */

async function loadLibrary(reload = false) {
  const main = $('#loading');
  main.classList.remove('hide');
  try {
    const data = await api('/api/' + (reload ? 'reload' : 'library'));
    library = data.items;
    store.set('library', library);
    api('/api/links').then(l => store.set('hosts', [...new Set(l.links.map(u => new URL(u).host))])).catch(() => {});
    render();
  } catch (e) {
    library = store.get('library', []);
    $('#loading').textContent = 'Não foi possível carregar os sites: ' + e.message;
    $('#loading').innerHTML += '<button class="btn" onclick="loadLibrary(true)">Tentar novamente</button>';
    return;
  }
  main.classList.add('hide');
}

function render() {
  renderContinue();
  renderGrid();
  updateNav();
}

/* Um episodio concluido nao deve aparecer em "Continuar assistindo", mas o
   registro fica em state.json para marcar o episodio como assistido na lista. */
function isFinished(p) {
  return p && p.duration > 0 && p.time >= p.duration - 2;
}

function renderContinue() {
  const progress = appState.progress;
  const entries = Object.entries(progress)
    .filter(([, p]) => p.time > 5 && p.duration > 0 && !isFinished(p))
    .sort((a, b) => (b[1].updated || 0) - (a[1].updated || 0)).slice(0, 8);
  const sec = $('#continue');
  $('#continueSection').classList.toggle('hide', !entries.length);
  sec.innerHTML = entries.map(([key, p]) => {
    const item = library.find(i => i.id === p.itemId || i.id === p.parentId);
    if (!item) return '';
    const done = Math.min(100, Math.round(p.time / p.duration * 100));
    const epLabel = item.category === 'movie' ? 'Filme' : `Ep ${p.ep}`;
    const season = seasonOf(item, p.seasonParam);
    return `<article class="continue-card" onclick="openDetail('${esc(item.id)}')">
      <div class="continue-poster">
        ${posterHtml(item)}
        <button class="playmini" onclick="event.stopPropagation();play('${esc(item.id)}', ${p.ep}, '${esc(p.seasonParam || '')}')">▶</button>
      </div>
      <div class="continue-info">
        <b>${esc(titleOf(item))}</b>
        <small>${esc(season ? season.name + ' • ' : '')}${epLabel} • ${fmtTime(p.duration - p.time)} restantes</small>
        <div class="bar"><i style="width:${done}%"></i></div>
      </div>
      <button class="x" title="Remover" onclick="event.stopPropagation();removeProgress('${esc(key)}')">×</button>
    </article>`;
  }).join('');
}

function imgUrl(src) {
  // os sites bloqueiam <img> externo (hotlink); a imagem passa pelo nosso servidor
  return src ? '/image?url=' + encodeURIComponent(src) : '';
}

function posterHtml(item, big = false) {
  const src = imgUrl(item.cover || item.backdrop);
  const fail = `this.onerror=null;this.style.display='none';this.nextElementSibling.style.display='flex'`;
  return src
    ? `<img src="${esc(src)}" alt="" loading="lazy" onerror="${fail}"><div class="poster-fallback" style="display:none">${esc(titleOf(item).slice(0, 2).toUpperCase())}</div>`
    : `<div class="poster-fallback">${esc(titleOf(item).slice(0, 2).toUpperCase())}</div>`;
}

/* Filtro de audio PT: os sites so marcam a dublagem no nome original
   ([Português Dublado]) ou no rotulo da variante (Áudio PT). O campo langs
   nao serve, porque mistura legenda e quase todo titulo tem pt. */
let filterPt = store.get('filterPt', false);

/* Modo compacto manual: nao e salvo, entao ao recarregar volta ao layout normal. */
let mobileMode = false;
function toggleMobileMode() {
  mobileMode = !mobileMode;
  document.body.classList.toggle('mobile-mode', mobileMode);
  const b = $('#mobileBtn');
  b.classList.toggle('on', mobileMode);
  b.setAttribute('aria-pressed', String(mobileMode));
  syncPlayerLayout();
  toast(mobileMode ? 'Modo celular ligado' : 'Modo celular desligado');
}

function hasPtAudio(item) {
  const raw = String(item.rawName || '').toLowerCase();
  if (/portugu[eê]s dublado|dublagem portugu[eê]s|áudio portugu[eê]s|audio portugu[eê]s/.test(raw)) return true;
  return !!item.variantLabel && /^áudio pt$/i.test(item.variantLabel);
}

async function renderGrid() {
  if (ui.tab === 'explore') return renderExplore();
  $('#exploreHelp').classList.add('hide');
  const favs = appState.favorites;
  let items = library;
  if (ui.tab === 'anime') items = items.filter(i => i.category === 'series' && i.anime);
  if (ui.tab === 'series') items = items.filter(i => i.category === 'series' && !i.anime);
  if (ui.tab === 'movies') items = items.filter(i => i.category === 'movie');
  if (ui.tab === 'favorites') items = items.filter(i => favs.includes(i.id));
  if (filterPt) items = items.filter(hasPtAudio);
  const q = ui.query.trim().toLowerCase();
  if (q) items = items.filter(i => (titleOf(i) + ' ' + (i.langs || []).join(' ') + ' ' + (i.description || '')).toLowerCase().includes(q));
  $('#resultCount').textContent = `${items.length} título${items.length === 1 ? '' : 's'}` + (filterPt ? ' · só áudio PT' : '');
  $('#grid').innerHTML = items.map(item => {
    const p = allProgressFor(item).sort((a, b) => (b.updated || 0) - (a.updated || 0))[0];
    return `<article class="card" onclick="openDetail('${esc(item.id)}')">
      <div class="poster">
        ${posterHtml(item)}
        <span class="badge">${item.category === 'movie' ? 'FILME' : (item.anime ? 'ANIME' : 'SÉRIE')}</span>
        ${(item.langs || []).length ? `<span class="lang">${esc(item.langs.slice(0, 2).join(' · '))}</span>` : ''}
        <button class="fav ${favs.includes(item.id) ? 'on' : ''}" title="Favorito" onclick="event.stopPropagation();toggleFav('${esc(item.id)}')">♥</button>
        ${p && p.duration ? `<div class="cardbar"><i style="width:${Math.min(100, Math.round(p.time / p.duration * 100))}%"></i></div>` : ''}
      </div>
      <h3>${esc(titleOf(item))}</h3>
      <p>${item.unavailable ? 'Site indisponível' : (item.category === 'movie' ? 'Filme' : ((item.seasons || []).filter(s => s.episodes).length || 1) + ' temporada(s)')} · ${esc((item.host || '').split('.')[1] || 'servidor')}</p>
    </article>`;
  }).join('') || `<div class="empty">Nada encontrado. Tente outra busca ou adicione links em <code>links.txt</code>.</div>`;
}

let exploreToken = 0;
let pendingLink = null;

async function renderExplore() {
  $('#exploreHelp').classList.remove('hide');
  const box = $('#siteButtons');
  const hosts = store.get('hosts', []);
  box.innerHTML = hosts.map(h => `<button class="sitebtn" onclick="openSiteSearch('${esc(h)}')">${esc(h)} ↗</button>`).join('');
  const q = ui.query.trim();
  $('#resultCount').textContent = q ? 'Buscando…' : 'Digite um nome para explorar';
  if (q.length < 2) {
    $('#grid').innerHTML = `<div class="empty">Busque por um título (ex: <b>naruto</b>, <b>one piece</b>) nos sites cadastrados.</div>`;
    return;
  }
  const token = ++exploreToken;
  $('#grid').innerHTML = `<div class="empty">Procurando “${esc(q)}” nos servidores…</div>`;
  try {
    const data = await api('/api/discover?q=' + encodeURIComponent(q));
    if (token !== exploreToken) return;
    store.set('hosts', data.hosts || []);
    $('#resultCount').textContent = `${data.results.length} resultado(s)`;
    $('#grid').innerHTML = data.results.map(r => {
      const src = imgUrl(r.cover);
      const img = src
        ? `<img src="${esc(src)}" alt="" loading="lazy" onerror="this.style.display='none'">`
        : `<div class="poster-fallback">${esc((r.title || '').slice(0, 2).toUpperCase())}</div>`;
      return `<article class="card explore-card">
        <div class="poster">${img}<span class="badge">${r.category === 'movie' ? 'FILME' : 'SÉRIE'}</span></div>
        <h3>${esc(r.title)}</h3>
        <p>${esc(r.host)}${r.episodes ? ' · ' + r.episodes + ' eps' : ''}</p>
        <button class="btn addbtn ${r.inLibrary ? 'done' : ''}" onclick="${r.inLibrary ? `openLibraryByParam('${esc(r.param)}','${esc(r.host)}')` : `pendingLink='${esc(r.url)}';addPendingLink()`}">
          ${r.inLibrary ? '✓ Na biblioteca' : '+ Adicionar'}
        </button>
      </article>`;
    }).join('') || `<div class="empty">Nada encontrado. Abra a busca dos sites em outra aba e cole o link do título em <b>🔗 Links</b>.</div>`;
  } catch (e) {
    if (token !== exploreToken) return;
    $('#grid').innerHTML = `<div class="empty">Erro na busca: ${esc(e.message)}</div>`;
  }
}

function openSiteSearch(host) {
  window.open('https://' + host + '/pt/search?keyword=' + encodeURIComponent(ui.query.trim()), '_blank');
}

function openLibraryByParam(param, host) {
  const item = library.find(i => i.param === param && i.host === host);
  if (item) openDetail(item.id);
}

async function addPendingLink() {
  if (!pendingLink) return;
  const url = pendingLink;
  pendingLink = null;
  toast('Adicionando à biblioteca…');
  try {
    await apiPost('/api/links', { links: [url], append: true });
    await loadLibrary(true);
    toast('Adicionado! Já está na sua biblioteca.');
  } catch (e) { toast('Erro: ' + e.message); }
}

async function apiPost(path, body) {
  const r = await fetch(withUser(path), {
    method: 'POST',
    headers: { 'Content-Type': 'application/json', 'X-LYPlay-User': currentUser },
    body: JSON.stringify(body)
  });
  const j = await r.json();
  if (!r.ok) {
    const err = new Error(j.error || 'Erro ao salvar');
    Object.assign(err, j);
    throw err;
  }
  return j;
}

/* ---------------- perfis ---------------- */

async function loadUsers() {
  try {
    const d = await api('/api/users');
    if (Array.isArray(d.users) && d.users.length) users = d.users;
  } catch (e) { /* mantem a lista padrao */ }
  renderProfileButton();
}

function renderProfileButton() {
  const b = $('#profileBtn');
  if (b) b.textContent = '👤 ' + userName() + ' ▾';
}

function renderProfileMenu() {
  const box = $('#profileMenu');
  if (!box) return;
  box.innerHTML = users.map(u => `
    <button class="${u.id === currentUser ? 'active' : ''}" onclick="setUser('${u.id}')">
      👤 ${esc(u.name)} ${u.id === currentUser ? '✓' : ''}
    </button>`).join('');
}

async function setUser(id) {
  id = String(id);
  $('#profileMenu')?.classList.remove('open');
  if (!users.some(u => u.id === id) || id === currentUser) return;
  // Fecha/salva o player antes de trocar, para o tempo nao ir para o outro perfil.
  state.saveNow?.(true);
  if (state.player) state.player.pause();
  if ($('#player').classList.contains('open')) closePlayer(true);
  currentUser = id;
  sessionStorage.setItem('lyplay:tabUser', id);
  localStorage.setItem('lyplay:user', id);
  renderProfileButton();
  await loadState();
  render();
  toast('Agora você é ' + userName());
}

/* ---------------- meus links ---------------- */

async function openLinks() {
  $('#linksModal').classList.add('open');
  document.body.style.overflow = 'hidden';
  $('#quickLink').value = '';
  $('#quickAddHint').textContent = 'Cole um link /detail/ e aperte Enter ou “Adicionar”. Ele entra no links.txt na hora.';
  $('#linksText').value = 'Carregando…';
  try {
    const data = await api('/api/links');
    $('#linksText').value = data.links.join('\n');
  } catch (e) {
    $('#linksText').value = '';
    toast('Erro ao ler links: ' + e.message);
  }
  setTimeout(() => $('#quickLink').focus(), 50);
}

function closeLinks() {
  $('#linksModal').classList.remove('open');
  document.body.style.overflow = '';
}

async function saveLinks() {
  const text = $('#linksText').value.trim();
  try {
    const data = await apiPost('/api/links', { text });
    $('#linksModal').classList.remove('open');
    document.body.style.overflow = '';
    store.set('hosts', [...new Set(data.links.map(u => new URL(u).host))]);
    await loadLibrary(true);
    toast(data.links.length + ' link(s) salvos. Biblioteca atualizada!');
  } catch (e) { toast('Erro: ' + e.message); }
}

async function quickAddLink() {
  const input = $('#quickLink');
  const text = input.value.trim();
  if (!text) { toast('Cole um link primeiro'); input.focus(); return; }
  const btn = $('#quickAddBtn');
  const label = btn.textContent;
  btn.disabled = true;
  btn.textContent = 'Adicionando…';
  try {
    const data = await apiPost('/api/links', { text, append: true });
    input.value = '';                         // pronto para o próximo link
    $('#linksText').value = data.links.join('\n');
    $('#quickAddHint').textContent = `Adicionado! Agora é ${data.links.length} link(s). Pode colar o próximo.`;
    store.set('hosts', [...new Set(data.links.map(u => new URL(u).host))]);
    await loadLibrary(true);
    toast('Link adicionado. Biblioteca atualizada!');
    input.focus();
  } catch (e) {
    toast('Erro: ' + e.message);
    input.focus();
  } finally {
    btn.disabled = false;
    btn.textContent = label;
  }
}

function allProgressFor(item) {
  const ps = Object.values(appState.progress);
  return ps.filter(p => p.itemId === item.id || p.parentId === item.id);
}

function toggleFav(id) {
  const favs = [...appState.favorites];
  const i = favs.indexOf(id);
  if (i >= 0) favs.splice(i, 1); else favs.push(id);
  saveFavorites(favs);
  renderGrid();
}

async function removeProgress(key) {
  await removeStateEntry(key);
  render();
  toast('Progresso removido');
}

function updateNav() {
  $$('.tab').forEach(t => t.classList.toggle('active', t.dataset.tab === ui.tab));
  $('#search').value = ui.query;
}

/* ---------------- detalhes ---------------- */

let detailItem = null;

let currentDetailId = null;

async function openDetail(id) {
  await loadState();   // pega o progresso mais recente salvo pelos outros aparelhos
  const item = library.find(i => i.id === id || i.parentId === id);
  if (!item) return;
  detailItem = item;
  currentDetailId = item.id;
  const seasons = item.seasons?.length ? item.seasons.filter(s => s.episodes > 0) : [];
  const usable = seasons.length ? seasons : [{ param: item.param, name: 'Temporada 1', episodes: item.totalEpisodes || 1, active: true }];
  const favs = appState.favorites;
  const resume = allProgressFor(item).sort((a, b) => (b.updated || 0) - (a.updated || 0))[0];
  $('#detailBody').innerHTML = `
    <div class="detail-hero" style="--bg:url('${esc(imgUrl(item.backdrop || item.cover || ''))}')">
      <div class="detail-poster">${posterHtml(item)}</div>
      <div class="detail-text">
        <span class="pill">${item.category === 'movie' ? 'FILME' : (item.anime ? 'ANIME' : 'SÉRIE')} ${item.langs?.length ? ' · ' + esc(item.langs.join(' · ')) : ''}</span>
        <h1>${esc(titleOf(item))}</h1>
        ${item.description ? `<p class="desc">${esc(item.description)}</p>` : ''}
        <div class="detail-actions">
          <button class="btn primary" onclick="play('${esc(item.id)}', ${resume?.ep || 1}, '${esc(resume?.seasonParam || usable[0].param)}')">▶ ${resume ? 'Continuar Ep ' + resume.ep : (item.category === 'movie' ? 'Assistir filme' : 'Assistir Ep 1')}</button>
          <button class="btn" onclick="toggleFav('${esc(item.id)}');if(currentDetailId)openDetail(currentDetailId);else renderGrid()">${favs.includes(item.id) ? '♥ Nos favoritos' : '♡ Favoritar'}</button>
        </div>
        <div class="server-note">Servidor: ${esc(item.host)}</div>
      </div>
    </div>
    <div class="season-tabs">
      ${item.category === 'movie' ? '' : usable.map(s => `<button class="st ${s.param === (resume?.seasonParam || usable[0].param) ? 'active' : ''}" onclick="loadEpisodes('${esc(item.id)}','${esc(s.param)}',this)">${esc(s.name)}</button>`).join('')}
    </div>
    <div class="episodes" id="episodeList"><div class="muted">Carregando episódios…</div></div>`;
  $('#detail').classList.add('open');
  document.body.style.overflow = 'hidden';
  const initial = resume?.seasonParam || usable[0].param;
  ui.seasonParam = initial;
  loadEpisodes(item.id, initial, null);
}

function closeDetail() {
  $('#detail').classList.remove('open');
  document.body.style.overflow = '';
}

async function loadEpisodes(id, sp, btn) {
  const item = library.find(i => i.id === id || i.parentId === id);
  ui.seasonParam = sp;
  if (btn) {
    $$('.st').forEach(b => b.classList.remove('active'));
    btn.classList.add('active');
  }
  const list = $('#episodeList');
  list.innerHTML = '<div class="muted">Carregando episódios…</div>';
  try {
    const data = await api(`/api/episodes?host=${encodeURIComponent(item.host)}&param=${encodeURIComponent(sp)}`);
    const season = (item.seasons || []).find(x => x.param === sp);
    const count = season?.episodes || item.totalEpisodes || 1;
    const shown = data.episodes.length ? data.episodes
      : Array.from({ length: Math.min(count, 500) }, (_, i) => ({ number: i + 1, title: item.category === 'movie' ? 'Filme completo' : 'Episódio ' + (i + 1) }));
    list.innerHTML = shown.map(e => {
      const p = pctForKey(progressKey(item.id, sp, e.number));
      const done = p && p.time > 5 && p.duration ? Math.min(100, Math.round(p.time / p.duration * 100)) : 0;
      return `<button class="ep ${p && done >= 95 ? 'watched' : ''}" onclick="play('${esc(item.id)}',${e.number},'${esc(sp)}')">
        <span class="epnum">${e.number}</span>
        <span class="eptitle">${esc(e.title || 'Episódio ' + e.number)}</span>
        ${done ? `<span class="epbar"><i style="width:${done}%"></i></span><span class="eppct">${done}%</span>` : ''}
        <span class="epplay">▶</span>
      </button>`;
    }).join('');
  } catch (e) {
    list.innerHTML = `<div class="empty">Erro ao carregar: ${esc(e.message)}</div>`;
  }
}

/* ---------------- player ---------------- */

async function play(id, ep, sp) {
  await loadState();   // sincroniza antes de decidir de onde retomar
  const item = library.find(i => i.id === id || i.parentId === id);
  if (!item) return;
  if (state.player && $('#player').classList.contains('open')) {
    state.player.pause(); state.player.src = ''; state.player.load();
  }
  closeDetail();
  $('#player').classList.add('open');
  document.body.style.overflow = 'hidden';
  $('#videoWrap').innerHTML = `<div class="loader">Carregando episódio ${ep}…</div>`;
  $('#playerTitle').textContent = titleOf(item) + (item.category === 'movie' ? '' : ` • Ep ${ep}`);
  $('#playerSub').textContent = (seasonOf(item, sp)?.name || '') + ' · ' + item.host;
  state.item = item; state.ep = ep; state.seasonParam = sp;

  try {
    const isMovie = item.category === 'movie' ? '&movie=1' : '';
    const data = await api(`/api/play?host=${encodeURIComponent(item.host)}&param=${encodeURIComponent(sp)}&ep=${ep}${isMovie}`);
    if (!data.sources?.length) throw new Error('Nenhuma fonte de vídeo encontrada');
    state.sources = data.sources;
    state.subtitles = data.subtitles || [];
    // legenda portuguesa primeiro
    state.subtitles.sort((a, b) => (a.lang === 'pt' ? -1 : b.lang === 'pt' ? 1 : 0));
    if (!state.subtitle && state.subtitles.some(s => s.lang === 'pt')) {
      state.subtitle = state.subtitles.find(s => s.lang === 'pt').label;
    }
    const epsData = await api(`/api/episodes?host=${encodeURIComponent(item.host)}&param=${encodeURIComponent(sp)}`).catch(() => ({ episodes: [] }));
    let count = (item.seasons || []).find(s => s.param === sp)?.episodes || item.totalEpisodes || 1;
    if (isMovie) count = 1;
    state.episodes = epsData.episodes.length ? epsData.episodes
      : Array.from({ length: count }, (_, i) => ({ number: i + 1, title: isMovie ? 'Filme completo' : 'Episódio ' + (i + 1) }));
    state.seasons = epsData.seasons || item.seasons || [];
    renderPlayerList();

    const savedQ = store.get('quality', '720p');
    state.quality = state.sources.some(s => s.label === savedQ) ? savedQ : state.sources[0].label;
    $('#videoWrap').innerHTML = `<video id="video" playsinline controls controlsList="nofullscreen"></video>
      <button class="video-next" id="videoNext" title="Pular créditos (N)" onclick="nextEpisode()">⏭ Próximo <small></small></button>`;
    const v = $('#video');
    state.player = v;
    v.src = '/media?url=' + encodeURIComponent(state.sources.find(s => s.label === state.quality).url) + '&host=' + encodeURIComponent(item.host);
    setupSubtitles(v);
    setupProgress(v);
    setupFloatingNext(v);
    loadSelects();
    const resume = appState.progress[progressKey(item.id, sp, ep)];
    if (resume && resume.time > 0 && resume.time < resume.duration * 0.98) {
      v.addEventListener('loadedmetadata', () => { v.currentTime = resume.time; toast('Voltou de ' + fmtTime(resume.time)); }, { once: true });
    }
    v.addEventListener('ended', () => {
      if (store.get('autoNext', true)) nextEpisode();
    });
    syncPlayerLayout();
    await v.play().catch(() => {});
  } catch (e) {
    $('#videoWrap').innerHTML = `<div class="empty">Não foi possível carregar: ${esc(e.message)}<br><button class="btn" onclick="play('${esc(item.id)}',${ep},'${esc(sp)}')">Tentar novamente</button></div>`;
  }
}

/* Navegação manual: pula os créditos finais sem esperar o vídeo acabar. */
function syncPlayerLayout() {
  const h = $('#player')?.querySelector('.player-head')?.offsetHeight || 57;
  document.documentElement.style.setProperty('--player-head-h', h + 'px');
}

function saveWatched() {
  const v = state.player;
  if (!state.item || !v || !isFinite(v.duration) || v.duration < 1) return;
  saveProgressEntry(progressKey(state.item.id, state.seasonParam, state.ep), {
    itemId: state.item.id, parentId: state.item.parentId || null,
    seasonParam: state.seasonParam, ep: state.ep,
    time: v.duration, duration: v.duration, updated: Date.now(),
    title: titleOf(state.item)
  });
}

function goEpisode(delta) {
  if (!state.item || !$('#player').classList.contains('open')) return;
  const ep = Number(state.ep) + delta;
  let targetEp = ep, targetSp = state.seasonParam;
  if (!(state.episodes || []).some(e => Number(e.number) === ep)) {
    // sai da temporada atual (primeiro/ultimo episodio) e tenta a vizinha
    const seasons = (state.seasons || []).filter(s => Number(s.episodes) > 0 || s.param === state.seasonParam);
    const idx = seasons.findIndex(s => s.param === state.seasonParam);
    const other = seasons[idx + delta];
    if (!other) { toast(delta > 0 ? 'Último episódio' : 'Primeiro episódio'); return; }
    targetSp = other.param;
    targetEp = delta > 0 ? 1 : (Number(other.episodes) || 1);
  }
  if (delta > 0) saveWatched(); else state.saveNow?.(true);
  toast(delta > 0 ? 'Próximo episódio…' : 'Episódio anterior');
  play(state.item.id, targetEp, targetSp);
}

function nextEpisode() { goEpisode(1); }
function prevEpisode() { goEpisode(-1); }

/* Botao dentro da area do video: aparece so nos ultimos 60 segundos. */
function setupFloatingNext(v) {
  const btn = $('#videoNext');
  if (!btn) return;
  const update = () => {
    const left = v.duration - v.currentTime;
    const isMovie = state.item?.category === 'movie';
    const show = !isMovie && isFinite(left) && left > 0 && left <= 120;
    btn.classList.toggle('show', show);
    if (show) btn.querySelector('small').textContent = Math.ceil(left) + 's';
  };
  v.addEventListener('timeupdate', update);
  v.addEventListener('seeked', update);
  v.addEventListener('loadedmetadata', update);
  v.addEventListener('ended', () => btn.classList.remove('show'));
  update();
}

/* Fullscreen no wrapper (nao no <video>) para o botao flutuante continuar visivel. */
function toggleFullscreen() {
  if (document.fullscreenElement) { document.exitFullscreen?.(); return; }
  $('#videoWrap').requestFullscreen?.().catch(() => state.player?.requestFullscreen?.());
}

function setupSubtitles(v) {
  state.subtitles.forEach(s => {
    const track = document.createElement('track');
    track.kind = 'subtitles';
    track.label = s.label;
    track.srclang = s.lang;
    track.src = '/media?url=' + encodeURIComponent(s.url) + '&host=' + encodeURIComponent(state.item.host);
    v.appendChild(track);
  });
  v.addEventListener('loadedmetadata', () => {
    [...v.textTracks].forEach(t => t.mode = 'disabled');
    const pref = store.get('subtitle', '');
    if (pref) {
      const t = [...v.textTracks].find(t => t.label === pref || t.language === pref);
      if (t) { t.mode = 'showing'; state.subtitle = pref; }
    }
  });
}

function setupProgress(v) {
  const key = progressKey(state.item.id, state.seasonParam, state.ep);
  state.lastSaved = 0;
  const entry = () => ({
    itemId: state.item.id, parentId: state.item.parentId || null,
    seasonParam: state.seasonParam, ep: state.ep,
    time: v.currentTime, duration: v.duration, updated: Date.now(),
    title: titleOf(state.item)
  });
  const save = (force = false) => {
    if (!v || !isFinite(v.duration) || v.duration < 1) return;
    const now = Date.now();
    if (!force && now - state.lastSaved < 4000) return;
    state.lastSaved = now;
    saveProgressEntry(key, entry());
  };
  state.saveNow = save;
  v.addEventListener('timeupdate', () => save());
  v.addEventListener('pause', () => save(true));
  v.addEventListener('seeked', () => save(true));
  // sendBeacon funciona mesmo quando a aba fecha (fetch normal pode ser cancelado)
  const bye = () => {
    if (v && isFinite(v.duration) && v.duration >= 1) {
      beaconState({ progress: { [key]: entry() } });
    }
  };
  window.removeEventListener('beforeunload', state.unloadHandler);
  state.unloadHandler = bye;
  window.addEventListener('beforeunload', bye);
  document.removeEventListener('visibilitychange', state.visHandler);
  state.visHandler = () => { if (document.hidden) bye(); };
  document.addEventListener('visibilitychange', state.visHandler);
  $('#player').addEventListener('click', e => { if (e.target.id === 'player') closePlayer(true); });
}

function closePlayer(saveOnly = false) {
  state.saveNow?.(true);
  if (!saveOnly && state.player) {
    state.player.pause();
    state.player.src = '';
    state.player.load();
  }
  $('#player').classList.remove('open');
  document.body.style.overflow = '';
  renderContinue();
  renderGrid();
}

function loadSelects() {
  $('#qualitySel').innerHTML = state.sources.map(s => `<option value="${esc(s.label)}" ${s.label === state.quality ? 'selected' : ''}>${esc(s.label)}</option>`).join('');
  if ($('#qualitySel').selectedIndex < 0) $('#qualitySel').selectedIndex = 0;
  $('#subSel').innerHTML = '<option value="">Desligadas</option>' + state.subtitles.map(s => `<option value="${esc(s.label)}" ${s.label === state.subtitle ? 'selected' : ''}>${esc(s.label)}</option>`).join('');
  $('#autoNext').checked = store.get('autoNext', true);
}

function setQuality(val) {
  const v = state.player;
  if (!v) return;
  const at = v.currentTime || 0;
  const playing = !v.paused;
  state.quality = val;
  store.set('quality', val);
  v.src = '/media?url=' + encodeURIComponent(state.sources.find(s => s.label === val).url) + '&host=' + encodeURIComponent(state.item.host);
  v.addEventListener('loadedmetadata', () => { v.currentTime = at; if (playing) v.play(); }, { once: true });
  toast('Qualidade: ' + val);
}

function setSubtitle(val) {
  state.subtitle = val;
  if (val) store.set('subtitle', val); else localStorage.removeItem('lyplay:subtitle');
  if (state.player) [...state.player.textTracks].forEach(t => t.mode = (t.label === val && val) ? 'showing' : 'disabled');
}

function renderPlayerList() {
  const box = $('#sideList');
  const seasons = state.seasons.filter(s => s.episodes > 0 || s.param === state.seasonParam);
  if (!seasons.length) seasons.push({ name: 'Temporada 1', param: state.seasonParam });
  box.innerHTML = `<div class="side-head">
      <select id="sideSeason" onchange="switchSeason(this.value)">
        ${seasons.map(s => `<option value="${esc(s.param)}" ${s.param === state.seasonParam ? 'selected' : ''}>${esc(s.name)}</option>`).join('')}
      </select>
      <label class="autonext"><input type="checkbox" id="autoNext" onchange="store.set('autoNext',this.checked)" checked> autopróximo</label>
    </div>
    <div class="episodes side">${state.episodes.map(e => `<button class="ep ${e.number === state.ep ? 'active' : ''} ${pctForKey(progressKey(state.item.id, state.seasonParam, e.number)) ? 'watched' : ''}" onclick="play('${esc(state.item.id)}',${e.number},'${esc(state.seasonParam)}')">
        <span class="epnum">${e.number}</span><span class="eptitle">${esc(e.title || 'Episódio ' + e.number)}</span><span class="epplay">▶</span>
      </button>`).join('')}</div>`;
  const cb = $('#autoNext');
  if (cb) cb.checked = store.get('autoNext', true);
}

async function switchSeason(sp) {
  const item = state.item;
  const d = await api(`/api/episodes?host=${encodeURIComponent(item.host)}&param=${encodeURIComponent(sp)}`);
  state.seasonParam = sp;
  const count = (state.item.seasons || []).find(s => s.param === sp)?.episodes || 1;
  state.episodes = d.episodes.length ? d.episodes
    : Array.from({ length: Math.min(count, 500) }, (_, i) => ({ number: i + 1, title: 'Episódio ' + (i + 1) }));
  renderPlayerList();
}

/* ---------------- transmitir para TV ---------------- */

let castList = [];
let castNetwork = null;
let castingDevice = null;

async function openCast() {
  $('#castModal').classList.add('open');
  await loadNetwork();
  await loadCastDevices(false);
}

function closeCast() {
  $('#castModal').classList.remove('open');
}

async function loadNetwork() {
  try {
    castNetwork = await api('/api/network');
    $('#lanUrl').textContent = castNetwork.url;
  } catch (e) { $('#lanUrl').textContent = 'localhost:' + location.port; }
}

async function loadCastDevices(refresh) {
  const box = $('#castDevices');
  box.innerHTML = '<div class="muted">Procurando aparelhos na rede…</div>';
  try {
    const data = await api('/api/devices' + (refresh ? '?refresh=1' : ''));
    castList = data.devices || [];
    if (!castList.length) {
      box.innerHTML = `<div class="empty small">Nenhuma TV encontrada agora.<br>Verifique se a TV está na mesma Wi-Fi e se o DLNA/UPnP está ligado.<br>Você também pode usar o endereço do navegador abaixo.</div>`;
      await updateCastOwner();
      return;
    }
    box.innerHTML = castList.map((d, i) => `<button class="castdevice ${castingDevice === d.location ? 'on' : ''}" onclick="castToDevice(${i})">
      <span class="casticon">📺</span>
      <span><b>${esc(d.name)}</b><small>${esc(d.model || d.location)}</small></span>
      <span class="castgo">▶</span>
    </button>`).join('');
  } catch (e) {
    box.innerHTML = `<div class="empty small">Erro ao procurar: ${esc(e.message)}</div>`;
  }
  await updateCastOwner();
}

async function updateCastOwner() {
  const box = $('#castOwner');
  if (!box) return;
  const dev = castingDevice || castList[0]?.location;
  if (!dev) { box.textContent = ''; return; }
  try {
    const o = await api('/api/tv/owner?device=' + encodeURIComponent(dev));
    box.innerHTML = o.owner
      ? `📺 TV ocupada por <b>${esc(o.name || userName(o.owner))}</b>`
      : `Transmitindo como <b>${esc(userName())}</b>`;
  } catch (e) { box.textContent = ''; }
}

async function castToDevice(indexOrManual) {
  const device = typeof indexOrManual === 'number'
    ? castList[indexOrManual]?.location : indexOrManual;
  if (!device || !state.player) { toast('Nenhum aparelho ou vídeo selecionado'); return; }
  const box = $('#castDevices');
  try {
    if (!state.item) throw new Error('Abra um episódio antes de transmitir');
    // TVs nao tocam HLS: o servidor converte para MP4 e guarda em cache.
    let info = await apiPost('/api/tv/prepare', {
      host: state.item.host, param: state.seasonParam, ep: state.ep,
      movie: state.item.category === 'movie', quality: state.quality || '720p'
    });
    if (info.error) throw new Error(info.error);
    while (info.status === 'preparing') {
      box.innerHTML = `<div class="muted">Preparando o vídeo para a TV… ${info.progress || 0}%</div>`;
      await new Promise(r => setTimeout(r, 1500));
      info = await api('/api/tv/status?key=' + encodeURIComponent(info.key));
      if (info.error) throw new Error(info.error);
    }
    if (info.status !== 'ready') throw new Error('Não foi possível preparar o vídeo');
    box.innerHTML = '<div class="muted">Mandando para a TV…</div>';
    const url = (castNetwork?.url || location.origin) + info.url;
    const castBody = { device, url, title: $('#playerTitle').textContent || 'LYPlay' };
    let r;
    try {
      r = await apiPost('/api/cast', castBody);
    } catch (e) {
      if (!e.owner) throw e;
      if (!confirm(`A TV está com ${e.name || userName(e.owner)}. Assumir a transmissão?`)) throw e;
      r = await apiPost('/api/cast', { ...castBody, takeover: true });
    }
    castingDevice = device;
    state.player.pause();
    const nome = r.device?.name || 'a TV';
    if (store.get('autoNext', true) && state.item.category !== 'movie') {
      await apiPost('/api/tv/autonext/start', {
        device, takeover: true, host: state.item.host, param: state.seasonParam,
        ep: state.ep, movie: false, quality: state.quality || '720p',
        seasons: state.seasons || [], itemId: state.item.id,
        baseTitle: titleOf(state.item)
      }).catch(() => {});
      toast('Transmitindo como ' + userName() + ' para ' + nome + ' · próximo automático ligado');
    } else {
      toast('Transmitindo como ' + userName() + ' para ' + nome + ' em MP4');
    }
    await loadCastDevices(false);
  } catch (e) {
    if (e.owner) toast('A TV está com ' + (e.name || userName(e.owner)));
    else toast('Não deu para transmitir: ' + e.message);
    if (castList.length) await loadCastDevices(false);
  }
}

async function stopCasting() {
  if (!castingDevice) { toast('Nenhuma transmissão ativa'); return; }
  try {
    await apiPost('/api/tv/autonext/stop', { device: castingDevice, user: currentUser });
    await apiPost('/api/cast/stop', { device: castingDevice, user: currentUser });
    castingDevice = null;
    toast('Transmissão parada');
    await loadCastDevices(false);
  } catch (e) {
    if (e.owner) toast('A TV está com ' + (e.name || userName(e.owner)));
    else toast('Erro: ' + e.message);
  }
}

async function copyLan() {
  const url = $('#lanUrl').textContent;
  try {
    await navigator.clipboard.writeText(url);
    toast('Endereço copiado!');
  } catch {
    const t = document.createElement('textarea');
    t.value = url; document.body.appendChild(t); t.select();
    document.execCommand('copy'); t.remove();
    toast('Endereço copiado!');
  }
}

/* ---------------- eventos ---------------- */

let toastTimer;
function toast(msg) {
  const t = $('#toast');
  t.textContent = msg;
  t.classList.add('show');
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => t.classList.remove('show'), 2600);
}

document.addEventListener('DOMContentLoaded', () => {
  renderProfileButton();
  $('#profileBtn').onclick = e => {
    e.stopPropagation();
    renderProfileMenu();
    $('#profileMenu').classList.toggle('open');
  };
  document.addEventListener('click', e => {
    if (!e.target.closest('.profile-wrap')) $('#profileMenu').classList.remove('open');
  });
  $$('.tab').forEach(b => b.onclick = () => {
    if ($('#detail').classList.contains('open')) closeDetail();
    ui.tab = b.dataset.tab; renderGrid(); updateNav();
  });
  let searchTimer;
  $('#search').addEventListener('input', e => {
    ui.query = e.target.value;
    clearTimeout(searchTimer);
    searchTimer = setTimeout(renderGrid, ui.tab === 'explore' ? 450 : 0);
  });
  $('#reloadBtn').onclick = () => { ui.query = ''; loadLibrary(true); toast('Recarregando links.txt…'); };
  $('#ptBtn').classList.toggle('on', filterPt);
  $('#ptBtn').onclick = () => {
    filterPt = !filterPt;
    store.set('filterPt', filterPt);
    $('#ptBtn').classList.toggle('on', filterPt);
    renderGrid();
  };
  $('#mobileBtn').onclick = toggleMobileMode;
  $('#linksBtn').onclick = openLinks;
  $('#closeLinks').onclick = closeLinks;
  $('#cancelLinks').onclick = closeLinks;
  $('#saveLinks').onclick = saveLinks;
  $('#quickAddBtn').onclick = quickAddLink;
  $('#quickLink').addEventListener('keydown', e => {
    if (e.key === 'Enter') { e.preventDefault(); quickAddLink(); }
  });
  $('#closeDetail').onclick = closeDetail;
  $('#closePlayer').onclick = () => closePlayer(false);
  $('#prevEp').onclick = prevEpisode;
  $('#nextEp').onclick = nextEpisode;
  $('#fullscreenBtn').onclick = toggleFullscreen;
  window.addEventListener('resize', syncPlayerLayout);
  syncPlayerLayout();
  $('#qualitySel').onchange = e => setQuality(e.target.value);
  $('#subSel').onchange = e => setSubtitle(e.target.value);
  $('#castBtn').onclick = openCast;
  $('#closeCast').onclick = closeCast;
  $('#refreshCast').onclick = () => loadCastDevices(true);
  $('#stopCast').onclick = stopCasting;
  $('#castManualBtn').onclick = () => castToDevice($('#castManual').value.trim());
  $('#copyLan').onclick = copyLan;
  document.addEventListener('keydown', e => {
    if (e.key === 'Escape') {
      if ($('#castModal').classList.contains('open')) closeCast();
      else if ($('#player').classList.contains('open')) closePlayer(false);
      else if ($('#linksModal').classList.contains('open')) closeLinks();
      else if ($('#detail').classList.contains('open')) closeDetail();
    }
    if (!state.player || !$('#player').classList.contains('open')) return;
    if (['INPUT', 'SELECT'].includes(document.activeElement.tagName)) return;
    if (e.key === 'n' || e.key === 'N') { nextEpisode(); e.preventDefault(); }
    if (e.key === 'p' || e.key === 'P') { prevEpisode(); e.preventDefault(); }
    if (e.key === 'ArrowRight') { state.player.currentTime += 10; e.preventDefault(); }
    if (e.key === 'ArrowLeft') { state.player.currentTime -= 10; e.preventDefault(); }
    if (e.key === 'f' || e.key === 'F') { toggleFullscreen(); e.preventDefault(); }
    if (e.key === ' ') { state.player.paused ? state.player.play() : state.player.pause(); e.preventDefault(); }
  });
  loadUsers().finally(() => loadState().finally(loadLibrary));
});
