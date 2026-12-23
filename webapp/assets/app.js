/* Trascrittore — interfaccia di lettura (JavaScript senza dipendenze). */
(() => {
  'use strict';

  const $ = (sel, el = document) => el.querySelector(sel);
  const $$ = (sel, el = document) => Array.from(el.querySelectorAll(sel));
  const body = document.body;
  const content = $('#content');
  const side = $('#side');
  const sideBody = $('#side-body');
  const qInput = $('#q');
  const searchForm = $('#search-form');
  const sideToggle = $('#side-toggle');
  const searchToggle = $('#search-toggle');
  const backLink = $('#back');
  const settingsLink = $('#settings-link');
  const live = $('#live');
  const HOME = backLink.getAttribute('href');
  const mqMobile = window.matchMedia('(max-width: 900px)');

  const NO_FILTERS = { k: 'all', w: '', from: '', to: '' };
  const state = {
    data: null, days: [], dayMap: new Map(), monthMap: new Map(), yms: [], cuts: [0, 0], anyPending: false,
    view: null, current: null, ctxYm: null, calYm: null, prev: null, next: null,
    lastDay: null, search: null, searchSnap: null, sideMode: null, seq: 0,
  };

  // ── Icone (tratti in stile Lucide) ────────────────────────────────────────
  const P = {
    chevL: '<path d="m15 18-6-6 6-6"/>',
    chevR: '<path d="m9 18 6-6-6-6"/>',
    chevDown: '<path d="m6 9 6 6 6-6"/>',
    calendar: '<rect width="18" height="18" x="3" y="4" rx="2"/><path d="M16 2v4"/><path d="M8 2v4"/><path d="M3 10h18"/>',
    filters: '<path d="M21 4h-7"/><path d="M10 4H3"/><path d="M21 12h-9"/><path d="M8 12H3"/><path d="M21 20h-5"/><path d="M12 20H3"/><path d="M14 2v4"/><path d="M8 10v4"/><path d="M16 18v4"/>',
    download: '<path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4"/><path d="m7 10 5 5 5-5"/><path d="M12 15V3"/>',
    fileText: '<path d="M15 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V7Z"/><path d="M14 2v4a2 2 0 0 0 2 2h4"/><path d="M16 13H8"/><path d="M16 17H8"/>',
    mic: '<path d="M12 2a3 3 0 0 0-3 3v7a3 3 0 0 0 6 0V5a3 3 0 0 0-3-3Z"/><path d="M19 10v2a7 7 0 0 1-14 0v-2"/><path d="M12 19v3"/>',
    video: '<path d="m16 13 5.223 3.482a.5.5 0 0 0 .777-.416V7.87a.5.5 0 0 0-.752-.432L16 10.5"/><rect x="2" y="6" width="14" height="12" rx="2"/>',
    image: '<rect width="18" height="18" x="3" y="3" rx="2"/><circle cx="9" cy="9" r="2"/><path d="m21 15-3.1-3.1a2 2 0 0 0-2.8 0L6 21"/>',
    film: '<rect width="18" height="18" x="3" y="3" rx="2"/><path d="M7 3v18"/><path d="M3 7.5h4"/><path d="M3 12h18"/><path d="M3 16.5h4"/><path d="M17 3v18"/><path d="M17 7.5h4"/><path d="M17 16.5h4"/>',
    file: '<path d="M15 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V7Z"/><path d="M14 2v4a2 2 0 0 0 2 2h4"/>',
    music: '<path d="M9 18V5l12-2v13"/><circle cx="6" cy="18" r="3"/><circle cx="18" cy="16" r="3"/>',
    sticker: '<path d="M15.5 3H5a2 2 0 0 0-2 2v14c0 1.1.9 2 2 2h14a2 2 0 0 0 2-2V8.5Z"/><path d="M15 3v4a2 2 0 0 0 2 2h4"/><path d="M8 13h.01"/><path d="M16 13h.01"/><path d="M10 16s.8 1 2 1 2-1 2-1"/>',
    poll: '<path d="M3 3v16a2 2 0 0 0 2 2h16"/><path d="M18 17V9"/><path d="M13 17V5"/><path d="M8 17v-3"/>',
    mapPin: '<path d="M20 10c0 4.993-5.539 10.193-7.399 11.799a1 1 0 0 1-1.202 0C9.539 20.193 4 14.993 4 10a8 8 0 0 1 16 0"/><circle cx="12" cy="10" r="3"/>',
    user: '<path d="M19 21v-2a4 4 0 0 0-4-4H9a4 4 0 0 0-4 4v2"/><circle cx="12" cy="7" r="4"/>',
    dice: '<rect width="18" height="18" x="3" y="3" rx="2"/><path d="M16 8h.01"/><path d="M8 8h.01"/><path d="M8 16h.01"/><path d="M16 16h.01"/><path d="M12 12h.01"/>',
    box: '<path d="m7.5 4.27 9 5.15"/><path d="M21 8a2 2 0 0 0-1-1.73l-7-4a2 2 0 0 0-2 0l-7 4A2 2 0 0 0 3 8v8a2 2 0 0 0 1 1.73l7 4a2 2 0 0 0 2 0l7-4A2 2 0 0 0 21 16Z"/><path d="m3.3 7 8.7 5 8.7-5"/><path d="M12 22V12"/>',
    reply: '<path d="m9 17-5-5 5-5"/><path d="M20 18v-2a4 4 0 0 0-4-4H4"/>',
    forward: '<path d="m15 17 5-5-5-5"/><path d="M4 18v-2a4 4 0 0 1 4-4h12"/>',
    pin: '<path d="M12 17v5"/><path d="M9 10.76a2 2 0 0 1-1.11 1.79l-1.78.9A2 2 0 0 0 5 15.24V17h14v-1.76a2 2 0 0 0-1.11-1.79l-1.78-.9A2 2 0 0 1 15 10.76V6h1a2 2 0 0 0 0-4H8a2 2 0 0 0 0 4h1z"/>',
    info: '<circle cx="12" cy="12" r="10"/><path d="M12 16v-4"/><path d="M12 8h.01"/>',
    clock: '<circle cx="12" cy="12" r="10"/><path d="M12 6v6l4 2"/>',
    check: '<path d="M22 11.08V12a10 10 0 1 1-5.93-9.14"/><path d="m22 4-10 10.01-3-3"/>',
    alert: '<path d="m21.73 18-8-14a2 2 0 0 0-3.48 0l-8 14A2 2 0 0 0 4 21h16a2 2 0 0 0 1.73-3"/><path d="M12 9v4"/><path d="M12 17h.01"/>',
    sparkles: '<path d="M9.937 15.5A2 2 0 0 0 8.5 14.063l-6.135-1.582a.5.5 0 0 1 0-.962L8.5 9.936A2 2 0 0 0 9.937 8.5l1.582-6.135a.5.5 0 0 1 .963 0L14.063 8.5A2 2 0 0 0 15.5 9.937l6.135 1.581a.5.5 0 0 1 0 .964L15.5 14.063a2 2 0 0 0-1.437 1.437l-1.582 6.135a.5.5 0 0 1-.963 0z"/><path d="M20 3v4"/><path d="M22 5h-4"/><path d="M4 17v2"/><path d="M5 18H3"/>',
    settings: '<path d="M12.22 2h-.44a2 2 0 0 0-2 2v.18a2 2 0 0 1-1 1.73l-.43.25a2 2 0 0 1-2 0l-.15-.08a2 2 0 0 0-2.73.73l-.22.38a2 2 0 0 0 .73 2.73l.15.1a2 2 0 0 1 1 1.72v.51a2 2 0 0 1-1 1.74l-.15.09a2 2 0 0 0-.73 2.73l.22.38a2 2 0 0 0 2.73.73l.15-.08a2 2 0 0 1 2 0l.43.25a2 2 0 0 1 1 1.73V20a2 2 0 0 0 2 2h.44a2 2 0 0 0 2-2v-.18a2 2 0 0 1 1-1.73l.43-.25a2 2 0 0 1 2 0l.15.08a2 2 0 0 0 2.73-.73l.22-.39a2 2 0 0 0-.73-2.73l-.15-.08a2 2 0 0 1-1-1.74v-.5a2 2 0 0 1 1-1.74l.15-.09a2 2 0 0 0 .73-2.73l-.22-.38a2 2 0 0 0-2.73-.73l-.15.08a2 2 0 0 1-2 0l-.43-.25a2 2 0 0 1-1-1.73V4a2 2 0 0 0-2-2z"/><circle cx="12" cy="12" r="3"/>',
  };
  const ico = (name, size = 16, sw = 2) => `<svg aria-hidden="true" width="${size}" height="${size}" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="${sw}" stroke-linecap="round" stroke-linejoin="round">${P[name]}</svg>`;

  // ── Formattazione ─────────────────────────────────────────────────────────
  const pad = (n) => String(n).padStart(2, '0');
  const cap = (s) => (s ? s.charAt(0).toUpperCase() + s.slice(1) : '');
  const utcDate = (day) => new Date(day + 'T12:00:00Z');
  const fmtDayLong = (day) => cap(utcDate(day).toLocaleDateString('it-IT',
    { weekday: 'long', day: 'numeric', month: 'long', year: 'numeric', timeZone: 'UTC' }));
  const fmtDayRow = (day) => cap(utcDate(day).toLocaleDateString('it-IT',
    { weekday: 'long', day: 'numeric', timeZone: 'UTC' }));
  const ymDate = (ym) => new Date(ym + '-15T12:00:00Z');
  const ymLabel = (ym) => cap(ymDate(ym).toLocaleDateString('it-IT', { month: 'long', year: 'numeric', timeZone: 'UTC' }));
  const monthName = (ym) => ymDate(ym).toLocaleDateString('it-IT', { month: 'long', timeZone: 'UTC' });
  const fmtNum = (n) => Number(n || 0).toLocaleString('it-IT');
  const plural = (n, one, many) => `${fmtNum(n)} ${Number(n) === 1 ? one : many}`;
  const fmtDur = (secs) => {
    const s = Math.round(secs || 0);
    const h = Math.floor(s / 3600), m = Math.floor((s % 3600) / 60), x = s % 60;
    return h ? `${h}:${pad(m)}:${pad(x)}` : `${m}:${pad(x)}`;
  };
  const fmtAudio = (secs) => {
    const s = Math.round(secs || 0);
    if (s < 60) return `${s} s`;
    const m = Math.round(s / 60);
    return m < 60 ? `${m} min` : `${Math.floor(m / 60)} h ${pad(m % 60)} min`;
  };
  const esc = (s) => String(s ?? '').replace(/[&<>"']/g,
    (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
  const linkify = (s) => {
    const str = String(s ?? '');
    const re = /\bhttps?:\/\/[^\s<>"']+/g;
    let out = '';
    let last = 0;
    let m;
    while ((m = re.exec(str))) {
      let url = m[0];
      let trail = '';
      while (/[.,;:!?)\]]$/.test(url)) { trail = url.slice(-1) + trail; url = url.slice(0, -1); }
      out += esc(str.slice(last, m.index))
        + `<a href="${esc(url)}" target="_blank" rel="noopener noreferrer">${esc(url)}</a>` + esc(trail);
      last = m.index + m[0].length;
    }
    return out + esc(str.slice(last));
  };
  const colorClass = (key) => (key === null || key === undefined ? 'cx' : 'c' + (Number(key) % 8));
  const initial = (name) => { const ch = Array.from(String(name || '').trim())[0]; return ch ? ch.toUpperCase() : '?'; };
  const secsOf = (t) => { const [h, m, s] = t.split(':').map(Number); return h * 3600 + m * 60 + (s || 0); };
  const hm = (t) => String(t || '').slice(0, 5);
  const localKey = (d) => `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}`;
  const validDay = (s) => (/^\d{4}-\d{2}-\d{2}$/.test(s || '') ? s : '');

  // «oggi alle 06:12», «ieri alle 06:12», «l'8 dicembre alle 06:12»
  function relWhen(iso) {
    const d = new Date(iso);
    if (Number.isNaN(d.getTime())) return '';
    const now = new Date();
    const yest = new Date(now);
    yest.setDate(now.getDate() - 1);
    const time = d.toLocaleTimeString('it-IT', { hour: '2-digit', minute: '2-digit' });
    if (localKey(d) === localKey(now)) return `oggi alle ${time}`;
    if (localKey(d) === localKey(yest)) return `ieri alle ${time}`;
    const n = d.getDate();
    const art = n === 1 || n === 8 || n === 11 ? `l'${n}` : `il ${n}`;
    const year = d.getFullYear() !== now.getFullYear() ? ' ' + d.getFullYear() : '';
    return `${art} ${d.toLocaleDateString('it-IT', { month: 'long' })}${year} alle ${time}`;
  }

  // ── API ───────────────────────────────────────────────────────────────────
  async function request(url, options = {}) {
    let r;
    try {
      r = await fetch(url, { credentials: 'same-origin', ...options, headers: { Accept: 'application/json', ...options.headers } });
    } catch { throw new Error('Il server non risponde. Controlla la connessione e riprova.'); }
    if (r.status === 401) { location.reload(); throw new Error('Sessione scaduta: accedi di nuovo.'); }
    let j;
    try { j = await r.json(); } catch { throw new Error(`Risposta non valida dal server (${r.status})`); }
    if (!r.ok) throw new Error(j.error || `Errore ${r.status}`);
    return j;
  }

  function api(path, params = {}) {
    const url = new URL('api/' + path, location.href);
    for (const [k, v] of Object.entries(params)) url.searchParams.set(k, v);
    return request(url);
  }

  // Le uniche scritture: le impostazioni. JSON e stessa origine (il server rifiuta il resto).
  const apiPost = (path, data) => request(new URL('api/' + path, location.href),
    { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(data) });

  const busy = (on) => content.setAttribute('aria-busy', on ? 'true' : 'false');
  const noticeCard = (text) => `<section class="card notice"><p>${esc(text)}</p></section>`;
  function showError(msg) {
    busy(false);
    body.classList.remove('has-bar');
    content.innerHTML = `<section class="card notice err" role="alert">${ico('alert', 18)}<p>${esc(msg)}</p>
      <button type="button" class="btn" data-retry>Riprova</button></section>`;
  }

  // ── Vista corrente: classi, intestazione, pannello laterale ───────────────
  function enterView(v) {
    if (state.view === 'search' && v !== 'search' && state.search && state.search.ready) {
      state.searchSnap = { key: state.search.key, html: content.innerHTML, y: window.scrollY,
                           page: state.search.page, by: state.search.by };
    }
    const changed = state.view !== v;
    state.view = v;
    body.classList.remove('v-day', 'v-month', 'v-search', 'v-settings', 'has-bar');
    body.classList.add('v-' + v);
    const inSearch = v === 'search';
    if (inSearch || v === 'settings') {
      backLink.href = state.lastDay ? '#/d/' + state.lastDay : '#/';
      backLink.setAttribute('aria-label', 'Torna al giorno');
      backLink.title = 'Torna al giorno';
    } else {
      backLink.href = HOME;
      backLink.setAttribute('aria-label', 'Torna alla home');
      backLink.title = 'Torna alla home';
    }
    if (!inSearch) {
      if (document.activeElement !== qInput) { qInput.value = ''; syncClear(); }
      body.classList.remove('search-open');
      searchToggle.setAttribute('aria-expanded', 'false');
    }
    if (v === 'settings') settingsLink.setAttribute('aria-current', 'page');
    else settingsLink.removeAttribute('aria-current');
    sideToggle.innerHTML = ico(inSearch ? 'filters' : 'calendar', 20);
    sideToggle.setAttribute('aria-label', inSearch ? 'Apri i filtri' : 'Apri il calendario');
    if (changed) content.innerHTML = noticeCard('Caricamento…');
  }

  function renderSide() {
    if (state.view === 'search') { renderFilters(); return; }
    side.setAttribute('aria-label', 'Calendario e archivio');
    $('#side-title').textContent = 'Calendario';
    sideBody.innerHTML = calendarCard() + archiveCard() + statusCard();
    state.sideMode = 'cal';
  }

  // ── Calendario di un mese ─────────────────────────────────────────────────
  const heat = (n) => (n <= state.cuts[0] ? 1 : n <= state.cuts[1] ? 2 : 3);

  function calendarCard() {
    const ym = state.calYm;
    const i = state.yms.indexOf(ym);
    const [y, m] = ym.split('-').map(Number);
    const lead = (new Date(Date.UTC(y, m - 1, 1)).getUTCDay() + 6) % 7;      // settimana da lunedì
    const daysIn = new Date(Date.UTC(y, m, 0)).getUTCDate();
    const mon = monthName(ym);
    let cells = '<span></span>'.repeat(lead);
    for (let d = 1; d <= daysIn; d++) {
      const day = `${ym}-${pad(d)}`;
      const info = state.dayMap.get(day);
      if (!info) { cells += `<span class="cd">${d}</span>`; continue; }
      const sel = day === state.current;
      const label = `${d} ${mon}: ${plural(info.n, 'messaggio', 'messaggi')}`
        + (info.v ? `, ${plural(info.v, 'vocale', 'vocali')}` : '') + (info.p ? `, ${info.p} in coda` : '');
      cells += `<a class="cd lv${heat(info.n)}${sel ? ' sel' : ''}" href="#/d/${day}" aria-label="${esc(label)}"`
        + `${sel ? ' aria-current="date"' : ''}>${d}${info.p ? '<span class="pdot"></span>' : ''}</a>`;
    }
    return `<section class="card cal" id="calcard" aria-labelledby="cal-title">
      <div class="cal-head">
        <button type="button" class="navbtn" data-cal="-1" aria-label="Mese precedente"${i <= 0 ? ' disabled' : ''}>${ico('chevL')}</button>
        <h2 id="cal-title">${esc(ymLabel(ym))}</h2>
        <button type="button" class="navbtn" data-cal="1" aria-label="Mese successivo"${i >= state.yms.length - 1 ? ' disabled' : ''}>${ico('chevR')}</button>
      </div>
      <div class="cal-wd" aria-hidden="true"><span>L</span><span>M</span><span>M</span><span>G</span><span>V</span><span>S</span><span>D</span></div>
      <div class="cal-grid">${cells}</div>
      <div class="cal-legend" aria-hidden="true">
        <span class="legend-scale">Meno<i class="lv0"></i><i class="lv1"></i><i class="lv2"></i><i class="lv3"></i>Più</span>
        ${state.anyPending ? '<span class="legend-pend"><i></i>vocali in coda</span>' : ''}
      </div>
    </section>`;
  }

  function moveCal(delta) {
    const i = state.yms.indexOf(state.calYm) + delta;
    if (i < 0 || i >= state.yms.length) return;
    state.calYm = state.yms[i];
    $('#calcard').outerHTML = calendarCard();
    const btn = $(`#calcard [data-cal="${delta}"]`);
    (btn && !btn.disabled ? btn : $(`#calcard [data-cal="${-delta}"]`)).focus();
  }

  // ── Archivio per mese (raggruppato per anno quando gli anni sono più d'uno) ─
  function archiveCard() {
    const months = state.data.months.slice().reverse();
    const years = [...new Set(months.map((mo) => mo.ym.slice(0, 4)))];
    const grouped = years.length > 1;
    const row = (mo) => `<a href="#/m/${mo.ym}"${mo.ym === state.ctxYm ? ' aria-current="true"' : ''}>`
      + `<span>${esc(grouped ? cap(monthName(mo.ym)) : ymLabel(mo.ym))}</span>`
      + `<span class="n">${plural(mo.n, 'messaggio', 'messaggi')}</span></a>`;
    let list;
    if (!grouped) {
      list = months.map(row).join('');
    } else {
      const ctxYear = (state.ctxYm || '').slice(0, 4) || years[0];
      list = years.map((y) => {
        const ms = months.filter((mo) => mo.ym.startsWith(y));
        const tot = ms.reduce((s, mo) => s + mo.n, 0);
        return `<details${y === ctxYear ? ' open' : ''}><summary>${ico('chevDown')}<span>${y}</span>`
          + `<span class="n">${plural(tot, 'messaggio', 'messaggi')}</span></summary>${ms.map(row).join('')}</details>`;
      }).join('');
    }
    return `<nav class="card arch" aria-labelledby="arch-title"><h2 class="label-caps" id="arch-title">Archivio</h2>${list}</nav>`;
  }

  // ── Stato dell'archivio ───────────────────────────────────────────────────
  function syncInfo() {
    const meta = state.data && state.data.meta;
    if (!meta) return null;
    const synced = meta.last_sync_at ? new Date(meta.last_sync_at) : null;
    const ok = synced && !Number.isNaN(synced.getTime());
    const stale = !ok || Date.now() - synced.getTime() > 36 * 3600 * 1000;
    // che cosa non va, dal più grave: Telegram, Mac fermo, Whisper fermo, chat muta da troppi giorni
    const why = meta.last_error ? 'err' : stale ? 'stale' : meta.transcribe_error ? 'whisper'
      : Number(meta.quiet_days) > 0 ? 'quiet' : 'ok';
    return { meta, synced: ok ? synced : null, why, level: why === 'err' || why === 'ok' ? why : 'warn' };
  }

  function nextRun(meta, synced) {
    const dt = String(meta.daily_time || '');
    if (!synced || !/^\d{1,2}:\d{2}$/.test(dt)) return '';
    const [h, m] = dt.split(':').map(Number);
    const at = `${pad(h)}:${pad(m)}`;
    const next = new Date(synced);
    next.setHours(h, m, 0, 0);
    if (next <= synced) next.setDate(next.getDate() + 1);
    const now = new Date();
    if (next <= now) return 'Il prossimo parte entro un’ora, se il Mac è acceso.';
    const tomorrow = new Date(now);
    tomorrow.setDate(now.getDate() + 1);
    const when = localKey(next) === localKey(now) ? 'oggi'
      : localKey(next) === localKey(tomorrow) ? 'domani'
        : `il ${next.toLocaleDateString('it-IT', { day: 'numeric', month: 'long' })}`;
    return `Il prossimo parte ${when} dopo le ${at}.`;
  }

  function renderSync() {
    const el = $('#sync');
    const s = syncInfo();
    if (!s) {
      el.className = 'sync warn';
      el.innerHTML = '<span class="dot" aria-hidden="true"></span>In attesa del primo aggiornamento';
      return;
    }
    const txt = s.level === 'err' ? 'Ultimo aggiornamento non riuscito'
      : s.synced ? `Aggiornato ${relWhen(s.meta.last_sync_at)}` : 'Mai aggiornato';
    el.className = 'sync ' + s.level;
    el.title = { stale: 'Nessun aggiornamento da più di un giorno', whisper: 'I vocali nuovi non si trascrivono',
      quiet: `Da ${fmtNum(s.meta.quiet_days)} giorni non arrivano messaggi` }[s.why] || '';
    el.innerHTML = `<span class="dot" aria-hidden="true"></span>${esc(txt)}`;
  }

  function statusCard() {
    const s = syncInfo();
    if (!s) return '';
    const t = s.meta.totals || {};
    const title = { ok: 'Archivio aggiornato', stale: 'Aggiornamento in ritardo', whisper: 'Trascrizioni ferme',
      quiet: 'Nessun messaggio nuovo', err: 'Ultimo aggiornamento non riuscito' }[s.why];
    let text = s.synced ? `Ultimo aggiornamento da Telegram ${relWhen(s.meta.last_sync_at)}.` : 'Nessun aggiornamento da Telegram finora.';
    let extra = '';
    if (s.level === 'err') {
      extra = `<p class="small">${esc(String(s.meta.last_error).slice(0, 200))}</p><p>Si riprova da solo al prossimo giro.</p>`;
    } else if (s.why === 'stale') {
      text += ' Il Mac che lo aggiorna forse è spento: si rimette in pari appena si riaccende.';
    } else if (s.why === 'whisper') {
      text += ' I vocali nuovi però non si trascrivono: restano in coda e si riprova a ogni giro.';
      extra = `<p class="small">${esc(String(s.meta.transcribe_error).slice(0, 200))}</p>`;
    } else if (s.why === 'quiet') {
      text += ` Da ${fmtNum(s.meta.quiet_days)} giorni non arrivano messaggi. Se nel gruppo avete scritto, il Trascrittore non li sta ricevendo.`;
    } else {
      const n = nextRun(s.meta, s.synced);
      if (n) text += ' ' + n;
    }
    const nv = t.n_voice || 0;
    const done = (t.t_done || 0) + (t.t_empty || 0);
    let voices = '';
    if (nv) {
      const pct = Math.min(100, Math.floor((done / nv) * 100));
      voices = `<div class="stat-row"><span>Vocali trascritti</span><b>${fmtNum(done)} di ${fmtNum(nv)}</b></div>
        <div class="bar" role="progressbar" aria-label="Vocali trascritti" aria-valuemin="0" aria-valuemax="100"
          aria-valuenow="${pct}" aria-valuetext="${fmtNum(done)} di ${fmtNum(nv)}"><div style="width: ${pct}%"></div></div>`;
      const notes = [];
      if (t.t_pending) notes.push(`${fmtNum(t.t_pending)} in coda: compaiono nella chat appena trascritti.`);
      if (t.t_failed) notes.push(`${plural(t.t_failed, 'non riuscito', 'non riusciti')}.`);
      if (notes.length) voices += `<p class="small">${notes.join(' ')}</p>`;
    }
    let review = '';
    const rv = s.meta.review;
    if (s.meta.review_error) {
      review = '<p class="small warn-line">Ultima revisione con l\'AI non riuscita: si riprova da sola al prossimo giro.</p>';
    } else if (rv && rv.done) {
      review = `<p class="small">Rivisti dall'AI: ${plural(rv.done, 'vocale', 'vocali')}, con ${plural(rv.fixes, 'correzione', 'correzioni')}`
        + `${rv.queued ? ` (altri ${fmtNum(rv.queued)} in revisione)` : ''}.</p>`;
    } else if (rv && rv.queued) {
      review = `<p class="small">In revisione con l'AI: ${plural(rv.queued, 'vocale', 'vocali')}.</p>`;
    }
    if (rv && rv.failed) {
      review += `<p class="small">${plural(rv.failed, 'vocale non rivisto: resta', 'vocali non rivisti: restano')} con il testo di Whisper.</p>`;
    }
    let backup = '';
    if (s.meta.backup_error) {
      backup = '<p class="small warn-line">Ultimo backup sul server non riuscito: si riprova da solo al prossimo giro.</p>';
    } else if (s.meta.last_backup_at) {
      backup = `<p class="small">Ultimo backup sul server: ${esc(relWhen(s.meta.last_backup_at))}.</p>`;
    }
    const ver = body.dataset.version ? `<p class="small">Trascrittore v${esc(body.dataset.version)}</p>` : '';
    return `<section class="card stat ${s.level}" aria-labelledby="stat-title">
      <div class="stat-title" id="stat-title">${ico(s.level === 'ok' ? 'check' : 'alert', 18)}${title}</div>
      <p>${esc(text)}</p>${extra}${voices}${review}${backup}
      <p class="small"><a href="#/impostazioni">Impostazioni della revisione con l'AI</a></p>${ver}
    </section>`;
  }

  // ── Messaggi ──────────────────────────────────────────────────────────────
  const KIND = {
    voice: { icon: 'mic', label: 'Vocale' }, video_note: { icon: 'video', label: 'Videomessaggio' },
    audio: { icon: 'music', label: 'Audio' }, photo: { icon: 'image', label: 'Foto' },
    video: { icon: 'video', label: 'Video' }, gif: { icon: 'film', label: 'GIF' },
    document: { icon: 'file', label: 'File' }, sticker: { icon: 'sticker', label: 'Sticker' },
    poll: { icon: 'poll', label: 'Sondaggio' }, location: { icon: 'mapPin', label: 'Posizione' },
    contact: { icon: 'user', label: 'Contatto' }, dice: { icon: 'dice', label: 'Dado' },
    other: { icon: 'box', label: 'Contenuto' },
  };
  const isVoice = (kind) => kind === 'voice' || kind === 'video_note';
  const PARTS = [[0, 'Notte'], [6 * 3600, 'Mattina'], [12 * 3600, 'Pomeriggio'], [18 * 3600, 'Sera']];
  const partOf = (t) => PARTS.reduce((p, [from, name]) => (t >= from ? name : p), PARTS[0][1]);
  const pendingPill = `<span class="pill-pend">${ico('clock', 12, 2.5)}In coda per la trascrizione</span>`;
  // etichetta dei vocali riletti da Claude, anche quando non c'era niente da correggere
  const aiPill = `<span class="pill-ai">${ico('sparkles', 12, 2)}Rivisto dall'AI</span>`;

  // Trascrizione rivista da Claude. I punti incerti sono sempre sottolineati; le parole corrette si
  // evidenziano a richiesta, perché sono tante e disturbano la lettura. Un tocco spiega che cosa
  // aveva scritto Whisper (o perché il pezzo è incerto).
  function reviewedText(marks) {
    return marks.map((p) => {
      if (typeof p === 'string') return linkify(p);
      if (p.o !== undefined) return `<span class="fx" data-o="${esc(p.o)}" data-r="${esc(p.r || '')}">${esc(p.t)}</span>`;
      return `<span class="dub" role="button" tabindex="0" data-d="${esc(p.d || '')}">${esc(p.t)}</span>`;
    }).join('');
  }

  function reviewedBlock(m) {
    const nf = m.marks.filter((p) => p && p.o !== undefined).length;
    const nd = m.marks.filter((p) => p && p.d !== undefined).length;
    const what = [nf ? plural(nf, 'correzione', 'correzioni') : '', nd ? plural(nd, 'punto incerto', 'punti incerti') : '']
      .filter(Boolean).join(' e ');
    const og = Boolean(m.review);       // il testo è cambiato, anche solo nella punteggiatura
    return `<p class="tr rv">${reviewedText(m.marks)}</p>`
      + (og ? `<p class="tr og" hidden>${linkify(m.transcript || '')}</p>` : '')
      + `<div class="rv-foot"><span class="rv-what">${what}</span><span class="rv-btns">`
      + (nf ? '<button type="button" class="linkbtn" data-fx>Evidenzia le correzioni</button>' : '')
      + (og ? '<button type="button" class="linkbtn" data-og>Testo di Whisper</button>' : '')
      + '</span></div>';
  }

  function transcriptBlock(m) {
    switch (m.tstatus) {
      case 'done':
        if (Array.isArray(m.marks) && m.marks.length) return reviewedBlock(m);
        return `<p class="tr">${linkify(m.review || m.transcript || '')}</p>`;
      case 'empty': return '<p class="tr muted">Nessun parlato riconoscibile.</p>';
      case 'failed': return `<p class="tr fail">${ico('alert', 14)}Trascrizione non riuscita.</p>`;
      default: return '<p class="tr muted">Il testo compare qui dopo il prossimo giro di trascrizione.</p>';
    }
  }

  // Ritorna l'HTML del contenuto non testuale; «tm» è l'orario da mostrare dentro il blocco
  // (vuoto per il primo messaggio di un gruppo, che ha l'orario nell'intestazione).
  function mediaBlock(m, tm) {
    const k = KIND[m.kind];
    if (!k) return '';
    const x = m.extra || {};
    if (isVoice(m.kind)) {
      const pending = !['done', 'empty', 'failed'].includes(m.tstatus);
      return `<div class="voice"><div class="voice-head">
          <span class="voice-ico" aria-hidden="true">${ico(k.icon, 15)}</span><b>${k.label} · ${fmtDur(m.duration)}</b>
          ${pending ? pendingPill : ''}${m.rv && m.tstatus === 'done' ? aiPill : ''}<span class="sp"></span>${tm}</div>
          ${transcriptBlock(m)}</div>`;
    }
    if (m.kind === 'poll') {
      const opts = (x.options || []).map((o) => `<li>${esc(o)}</li>`).join('');
      return `<div class="voice poll"><div class="voice-head">
          <span class="voice-ico" aria-hidden="true">${ico('poll', 15)}</span><b>Sondaggio</b><span class="sp"></span>${tm}</div>
          ${x.question ? `<p class="poll-q">${esc(x.question)}</p>` : ''}${opts ? `<ul>${opts}</ul>` : ''}</div>`;
    }
    let detail = '';
    let link = '';
    if (m.kind === 'location') {
      detail = esc([x.title, x.address].filter(Boolean).join(', '));
      if (x.lat != null && x.lon != null) {
        const la = encodeURIComponent(x.lat), lo = encodeURIComponent(x.lon);
        link = `<a href="https://www.openstreetmap.org/?mlat=${la}&amp;mlon=${lo}#map=16/${la}/${lo}" target="_blank" rel="noopener noreferrer">Apri la mappa</a>`;
      }
    } else if (m.kind === 'audio') {
      const name = x.title || x.name;
      detail = [name ? `«${esc(name)}»` : '', m.duration ? fmtDur(m.duration) : ''].filter(Boolean).join(' · ');
    } else if (m.kind === 'document' && x.name) detail = `«${esc(x.name)}»`;
    else if (m.kind === 'contact' && x.name) detail = esc(x.name);
    else if (m.kind === 'dice') detail = `${esc(x.emoji || '')} ${esc(x.value ?? '')}`.trim();
    else if (m.kind === 'video' && m.duration) detail = fmtDur(m.duration);
    else if (m.kind === 'sticker' && x.emoji) detail = esc(x.emoji);
    else if (m.kind === 'other' && x.type) detail = esc(x.type);
    return `<div class="chip">${ico(k.icon)}<b>${k.label}</b>${detail ? `<span class="det">${detail}</span>` : ''}${link}${tm}</div>`;
  }

  function replyQuote(m, replies) {
    const r = replies[m.reply_to];
    if (!r) {
      return `<div class="quote">${ico('reply', 14)}<span class="q">In risposta a un messaggio precedente</span></div>`;
    }
    const snip = String(r.snip || (KIND[r.kind] ? KIND[r.kind].label : '')).replace(/\s+/g, ' ');
    return `<a class="quote" href="#/d/${r.day}/m${m.reply_to}">${ico('reply', 14)}<span class="q">`
      + `<span class="sr">In risposta a </span><span class="name ${colorClass(r.sender_key)}">${esc(r.sender || '?')}</span>`
      + ` · ${esc(snip)}</span></a>`;
  }

  function renderItem(m, replies, first) {
    const tm = first ? '' : `<time class="t-in">${hm(m.time)}${m.edited ? ' · modificato' : ''}</time>`;
    let h = '';
    if (m.reply_to) h += replyQuote(m, replies);
    if (m.fwd) h += `<div class="fwd">${ico('forward', 14)}Inoltrato da ${esc(m.fwd)}</div>`;
    const media = mediaBlock(m, tm);
    h += media;
    if (m.text) h += `<p class="txt">${linkify(m.text)}${media ? '' : tm}</p>`;
    else if (!media && tm) h += `<p class="txt">${tm}</p>`;
    return `<div class="it" id="m${m.id}">${h}</div>`;
  }

  function serviceLine(m) {
    const text = `${m.sender ? m.sender + ' ' : ''}${m.text || ''}`.trim();
    const icon = /fissat/i.test(m.text || '') ? 'pin' : 'info';
    return `<p class="svc it" id="m${m.id}">${ico(icon, 14)}<span>${esc(text)} · ${hm(m.time)}</span></p>`;
  }

  // Raggruppa i messaggi consecutivi della stessa persona (a meno di 10 minuti l'uno dall'altro)
  // sotto un'unica intestazione, con i separatori notte / mattina / pomeriggio / sera.
  function renderMessages(msgs, replies) {
    let html = '';
    let part = null;
    let grp = null;
    const close = () => { if (grp) html += '</div></article>'; grp = null; };
    for (const m of msgs) {
      const t = secsOf(m.time);
      const p = partOf(t);
      if (p !== part) { close(); html += `<h2 class="tod">${p}</h2>`; part = p; }
      if (m.kind === 'service') { close(); html += serviceLine(m); continue; }
      const hasKey = m.sender_key !== null && m.sender_key !== undefined;
      const same = grp && (hasKey ? grp.key === m.sender_key : grp.key == null && grp.sender === m.sender)
        && t - grp.t <= 600;
      if (same) {
        html += renderItem(m, replies, false);
      } else {
        close();
        const cc = colorClass(m.sender_key);
        html += `<article class="grp"><span class="av ${cc}" aria-hidden="true">${esc(initial(m.sender))}</span>`
          + `<div class="grp-body"><div class="grp-head"><span class="name ${cc}">${esc(m.sender || 'Sconosciuto')}</span>`
          + `<time>${hm(m.time)}${m.edited ? ' · modificato' : ''}</time></div>`
          + renderItem(m, replies, true);
      }
      grp = { key: m.sender_key, sender: m.sender, t };
    }
    close();
    return html;
  }

  // ── Intestazione di giorno e mese ─────────────────────────────────────────
  function headCard(o) {
    const nav = (href, cls, label, icon) => (href
      ? `<a class="btn-icon ${cls}" href="${href}" aria-label="${label}" title="${label}">${ico(icon, 18)}</a>`
      : `<span class="btn-icon ${cls} off" aria-hidden="true">${ico(icon, 18)}</span>`);
    const acts = o.actions.map((a) => `<a class="btn${a.primary ? ' primary' : ''}" href="${esc(a.href)}">${ico(a.icon)}${a.label}</a>`).join('');
    return `<section class="card dayhead" aria-labelledby="view-title">
      <div class="dh-nav">${nav(o.prev, 'prev', o.prevLabel, 'chevL')}${nav(o.next, 'next', o.nextLabel, 'chevR')}</div>
      <div class="dh-title"><h1 id="view-title">${esc(o.title)}</h1><p>${o.sub}</p></div>
      ${acts ? `<div class="dh-actions">${acts}</div>` : ''}
    </section>`;
  }

  function statsLine(n, nVoice, secs, nPending) {
    const sub = [plural(n, 'messaggio', 'messaggi')];
    if (nVoice) sub.push(plural(nVoice, 'vocale', 'vocali'), `${fmtAudio(secs)}<span class="dsk"> di audio</span>`);
    if (nPending) sub.push(`${fmtNum(nPending)} in coda`);
    return sub.join(' · ');
  }

  // ── Vista: un giorno ──────────────────────────────────────────────────────
  async function showDay(day, focusId) {
    const seq = ++state.seq;
    enterView('day');
    state.current = day;
    state.ctxYm = state.calYm = day.slice(0, 7);
    state.lastDay = day;
    state.prev = state.next = null;
    renderSide();
    busy(true);
    let d;
    try { d = await api('day.php', { d: day }); } catch (e) { if (seq === state.seq) showError(e.message); return; }
    if (seq !== state.seq) return;                   // nel frattempo si è aperto altro
    state.prev = d.prev;
    state.next = d.next;
    const st = d.stats || { n: 0, n_voice: 0, voice_secs: 0, n_pending: 0 };
    const has = d.messages.length > 0;
    let html = headCard({
      prev: d.prev && `#/d/${d.prev}`, prevLabel: 'Giorno precedente',
      next: d.next && `#/d/${d.next}`, nextLabel: 'Giorno successivo',
      title: cap(d.label), sub: statsLine(st.n, st.n_voice, st.voice_secs, st.n_pending),
      actions: has ? [
        { label: 'Testo', href: `api/export.php?day=${day}&format=txt`, icon: 'download' },
        { label: 'Scarica in Word', href: `api/export.php?day=${day}&format=docx`, icon: 'fileText', primary: true },
      ] : [],
    });
    if (has) {
      html += `<section class="card msgs" aria-label="Messaggi del giorno">${renderMessages(d.messages, d.replies || {})}</section>`
        + '<p class="keys"><kbd>←</kbd> <kbd>→</kbd> giorno precedente o successivo · <kbd>/</kbd> cerca</p>';
    } else {
      html += noticeCard('Nessun messaggio in questo giorno.');
    }
    content.innerHTML = html;
    body.classList.toggle('has-bar', has);
    busy(false);
    document.title = `${cap(d.label)} · Trascrittore`;
    const target = focusId ? document.getElementById('m' + focusId) : null;
    if (target) {
      target.classList.add('focus');
      target.scrollIntoView({ block: 'center' });
    } else {
      window.scrollTo(0, 0);
    }
  }

  // ── Vista: riepilogo di un mese ───────────────────────────────────────────
  function showMonth(ym) {
    state.seq++;
    enterView('month');
    state.current = null;
    state.ctxYm = state.calYm = ym;
    const i = state.yms.indexOf(ym);
    state.prev = i > 0 ? state.yms[i - 1] : null;
    state.next = i >= 0 && i < state.yms.length - 1 ? state.yms[i + 1] : null;
    renderSide();
    busy(false);
    const mo = state.monthMap.get(ym);
    const head = {
      prev: state.prev && `#/m/${state.prev}`, prevLabel: 'Mese precedente',
      next: state.next && `#/m/${state.next}`, nextLabel: 'Mese successivo',
      title: ymLabel(ym), sub: mo ? statsLine(mo.n, mo.n_voice, mo.voice_secs, mo.n_pending) : 'Nessun messaggio',
      actions: mo ? [
        { label: 'Testo', href: `api/export.php?month=${ym}&format=txt`, icon: 'download' },
        { label: 'Markdown', href: `api/export.php?month=${ym}&format=md`, icon: 'download' },
        { label: '<span><span class="dsk">Scarica in </span>Word</span>', href: `api/export.php?month=${ym}&format=docx`, icon: 'fileText', primary: true },
      ] : [],
    };
    document.title = `${ymLabel(ym)} · Trascrittore`;
    if (!mo) {
      content.innerHTML = headCard(head) + noticeCard('Nessun messaggio in questo mese.');
      window.scrollTo(0, 0);
      return;
    }
    const anyP = mo.days.some((d) => d.p);
    const rows = mo.days.map((d) => `<tr><td><a href="#/d/${d.day}">${esc(fmtDayRow(d.day))}</a></td>`
      + `<td class="num">${fmtNum(d.n)}</td><td class="num">${d.v ? fmtNum(d.v) : '–'}</td>`
      + (anyP ? `<td class="num${d.p ? ' pend' : ''}">${d.p ? fmtNum(d.p) : ''}</td>` : '') + '</tr>').join('');
    content.innerHTML = headCard(head)
      + `<section class="card tablewrap"><table class="mtable"><caption class="sr">Giorni di ${esc(ymLabel(ym))}</caption>
        <thead><tr><th scope="col">Giorno</th><th scope="col" class="num">Messaggi</th><th scope="col" class="num">Vocali</th>
        ${anyP ? '<th scope="col" class="num">In coda</th>' : ''}</tr></thead><tbody>${rows}</tbody></table></section>`
      + '<p class="keys"><kbd>←</kbd> <kbd>→</kbd> mese precedente o successivo · <kbd>/</kbd> cerca</p>';
    body.classList.add('has-bar');
    window.scrollTo(0, 0);
  }

  // ── Vista: impostazioni della revisione con Claude ────────────────────────
  // La chiave si salva sul server e non torna mai qui: se ne vedono le ultime quattro cifre.
  // Il Mac legge le impostazioni a ogni giro, prova la chiave e ne rimanda l'esito.
  // I modelli arrivano dall'API (il Mac li legge a ogni prova della chiave): quelli nuovi
  // compaiono da soli. Questo elenco serve solo finché il Mac non li ha ancora letti.
  const FALLBACK_MODELS = [
    { id: 'claude-opus-5-6', name: 'Claude Opus 5.6' }, { id: 'claude-sonnet-5-6', name: 'Claude Sonnet 5.6' },
    { id: 'claude-haiku-5-5', name: 'Claude Haiku 5.5' }, { id: 'claude-fable-5-2', name: 'Claude Fable 5.2' },
    { id: 'claude-opus-5-5', name: 'Claude Opus 5.5' }, { id: 'claude-sonnet-5-5', name: 'Claude Sonnet 5.5' },
  ];
  const FAMILIES = [
    ['opus', 'Il più adatto a questo lavoro: attento al contesto, a un costo contenuto.'],
    ['sonnet', 'Costa la metà di Opus, un po\' meno attento ai dettagli.'],
    ['haiku', 'Costa pochissimo, ma si lascia sfuggire più errori.'],
    ['fable', 'Il più potente, al doppio del prezzo di Opus: qui serve di rado.'],
    ['mythos', 'Come Fable, riservato alle organizzazioni verificate.'],
  ];
  const famOf = (id) => FAMILIES.findIndex(([f]) => id.includes(`-${f}`));
  const verOf = (id) => (id.match(/\d+/g) || []).map(Number);
  const newer = (a, b) => {                       // il più nuovo prima: per data, se no per versione
    if (a.created_at && b.created_at && a.created_at !== b.created_at) return a.created_at < b.created_at ? 1 : -1;
    const x = verOf(a.id); const y = verOf(b.id);
    for (let i = 0; i < Math.max(x.length, y.length); i++) if ((x[i] || 0) !== (y[i] || 0)) return (y[i] || 0) - (x[i] || 0);
    return 0;
  };

  // In vista il più recente di ogni famiglia; gli altri (versioni precedenti) sotto «Altri modelli».
  function modelGroups(r) {
    const list = (r.models && r.models.length ? r.models : FALLBACK_MODELS).slice();
    if (r.model && !list.some((m) => m.id === r.model)) list.push({ id: r.model, name: r.model });
    list.sort(newer);
    const main = []; const rest = []; const seen = new Set();
    for (const m of list) {
      const f = famOf(m.id);
      if (f >= 0 && !seen.has(f)) { seen.add(f); main.push(m); } else rest.push(m);
    }
    main.sort((a, b) => famOf(a.id) - famOf(b.id));
    const month = Date.now() - 30 * 864e5;
    const deco = (m, latest) => {
      const f = famOf(m.id);
      return { ...m,
        tag: latest && f === 0 ? 'Consigliato' : (m.created_at && Date.parse(m.created_at) > month ? 'Nuovo' : ''),
        note: f < 0 ? 'Modello nuovo: si prova al prossimo giro.' : (latest ? FAMILIES[f][1] : 'Versione precedente.') };
    };
    return { main: main.map((m) => deco(m, true)), rest: rest.map((m) => deco(m, false)) };
  }
  const EFFORTS = [['low', 'Basso'], ['medium', 'Medio'], ['high', 'Alto']];
  const usd = (v) => `${Number(v || 0).toLocaleString('it-IT', { minimumFractionDigits: 2, maximumFractionDigits: 2 })} $`;
  const fmtDate = (day) => utcDate(day).toLocaleDateString('it-IT', { day: 'numeric', month: 'long', year: 'numeric', timeZone: 'UTC' });
  const conf = { data: null, editKey: false, flash: null };

  function announce(text) {
    live.textContent = '';
    setTimeout(() => { live.textContent = text; }, 60);
  }

  const flash = (where) => (conf.flash && conf.flash.where === where
    ? `<p class="set-msg${conf.flash.err ? ' err' : ''}">${ico(conf.flash.err ? 'alert' : 'check', 14, 2.5)}${esc(conf.flash.text)}</p>` : '');

  function keyCard(r) {
    let inner;
    if (r.has_key && !conf.editKey) {
      const c = r.check;
      let badge;
      let note;
      if (c && c.ok) {
        badge = `<span class="badge ok">${ico('check', 13, 2.5)}Funziona</span>`;
        note = `Provata ${esc(relWhen(c.checked_at))}: ${esc(c.model_name || c.model)} risponde.`;
      } else if (c) {
        badge = `<span class="badge err">${ico('alert', 13, 2.5)}Non funziona</span>`;
        note = `Provata ${esc(relWhen(c.checked_at))}. ${esc(c.error || 'Errore sconosciuto.')}`;
      }
      if (c && c.model !== r.model) note += ' Con il modello scelto ora il Mac la riprova al prossimo giro.';
      if (!c) {
        badge = `<span class="badge wait">${ico('clock', 13, 2.5)}Da provare</span>`;
        note = 'Il Mac la prova al prossimo giro, entro un\'ora. La prova è gratuita.';
      }
      inner = `<div class="keyrow"><code class="keyval">sk-ant-…${esc(r.key_end)}</code>${badge}<span class="sp"></span>
          <button type="button" class="btn" data-act="edit-key">Sostituisci</button>
          <button type="button" class="btn" data-act="remove-key">Rimuovi</button></div>
        <p class="set-note${c && !c.ok ? ' err' : ''}">${note}</p>`;
    } else {
      inner = `<form class="keyform" id="key-form" autocomplete="off" novalidate>
          <label for="key-input" class="sr">Chiave API di Anthropic</label>
          <input type="password" id="key-input" placeholder="sk-ant-…" autocomplete="off" autocapitalize="off" spellcheck="false">
          <button type="submit" class="btn primary">Salva la chiave</button>
          ${r.has_key ? '<button type="button" class="btn" data-act="cancel-key">Annulla</button>' : ''}
        </form>`;
    }
    return `<section class="card set" aria-labelledby="set-key"><h2 id="set-key">Chiave API di Anthropic</h2>
      <p class="set-help">Serve per far rileggere le trascrizioni a Claude. Si crea nella Console di Anthropic, alla voce
        <a href="https://platform.claude.com/settings/keys" target="_blank" rel="noopener noreferrer">API Keys</a>.
        Si salva cifrata e la può aprire solo il Mac: qui se ne vedono le ultime quattro cifre.</p>
      ${inner}${flash('key')}</section>`;
  }

  function modelCard(r, cost) {
    const g = modelGroups(r);
    const opt = (m) => {
      const c = cost && cost[m.id] > 0 ? `circa ${usd(cost[m.id])} al mese` : '';
      return `<label class="opt"><input type="radio" name="model" value="${esc(m.id)}"${m.id === r.model ? ' checked' : ''}>
        <span class="opt-body"><span class="opt-head"><b>${esc(m.name)}</b>${m.tag ? `<span class="tag">${m.tag}</span>` : ''}
        ${c ? `<span class="opt-cost">${c}</span>` : ''}</span><span class="opt-note">${m.note}</span></span></label>`;
    };
    const restOpen = g.rest.some((m) => m.id === r.model) ? ' open' : '';
    const rest = g.rest.length
      ? `<details class="more-models"${restOpen}><summary>Altri modelli (${g.rest.length})</summary>
          <div class="opts">${g.rest.map(opt).join('')}</div></details>` : '';
    return `<section class="card set" aria-labelledby="set-model"><h2 id="set-model">Modello</h2>
      <div class="opts" role="radiogroup" aria-labelledby="set-model">${g.main.map(opt).join('')}${rest}</div>
      <p class="set-note">${r.models && r.models.length
    ? 'L\'elenco viene dall\'account Anthropic e si aggiorna da solo una volta al giorno: i modelli nuovi compaiono qui.'
    : 'L\'elenco completo dei modelli arriva dopo la prima prova della chiave.'}
      ${cost && Object.values(cost).some((v) => v > 0) ? ' Costi stimati sui vocali degli ultimi 30 giorni, con le richieste immediate a prezzo pieno.' : ''}</p>
      ${flash('model')}</section>`;
  }

  function effortCard(r) {
    const btns = EFFORTS.map(([k, label]) => `<button type="button" data-effort="${k}" aria-pressed="${k === r.effort}">${label}</button>`).join('');
    return `<section class="card set" aria-labelledby="set-effort"><h2 id="set-effort">Ragionamento (effort)</h2>
      <p class="set-help">Quanto Claude ci pensa prima di rispondere. Più alto è più attento ai casi difficili, ma più lento e più caro.</p>
      <div class="seg" role="group" aria-labelledby="set-effort">${btns}</div>
      <p class="set-note">Consigliato: <b>medio</b>. Per sistemare punteggiatura e parole capite male basta. «Alto» costa di più e qui aggiunge poco.</p>
      ${flash('effort')}</section>`;
  }

  // «behind»: i vocali dei giorni in cui la revisione automatica era spenta, contati dal Mac.
  function autoCard(r, behind) {
    const left = behind && behind.notes > 0 ? behind : null;
    const one = left && left.notes === 1;
    const which = left ? `${plural(left.notes, 'vocale', 'vocali')} di ${plural(left.days, 'giorno', 'giorni')}` : '';
    let note;
    if (r.enabled) {
      note = `Attiva${r.since ? ` dal ${esc(fmtDate(r.since))}` : ''}: ogni mattina, dopo l'aggiornamento, Claude rilegge i vocali del giorno prima.`;
      if (!r.has_key) note += ' <b>Manca la chiave</b>: finché non c\'è, la revisione non parte.';
    } else {
      note = 'Spenta: i vocali nuovi restano come li ha scritti Whisper. Se la riaccendi riparte da oggi.';
      if (left) note += ` Finora ${one ? 'è rimasto' : 'sono rimasti'} da rivedere ${which}.`;
    }
    let ask = '';
    if (r.enabled && r.paused_from && left) {
      const cost = left.cost && left.cost[r.model] > 0 ? `, circa ${usd(left.cost[r.model])}` : '';
      ask = `<div class="set-ask"><p>Mentre era spenta ${one ? 'è rimasto' : 'sono rimasti'} da rivedere ${which}${cost}.</p>
        <div class="set-btns"><button type="button" class="btn" data-act="catch-up">Rivedi anche ${one ? 'questo' : 'questi'}</button>
        <button type="button" class="btn" data-act="leave">${one ? 'Lascialo' : 'Lasciali'} così</button></div></div>`;
    }
    return `<section class="card set" aria-labelledby="set-auto"><div class="switchrow"><div>
        <h2 id="set-auto">Revisione automatica</h2>
        <p class="set-help">Fa rivedere da sola, ogni giorno, le trascrizioni dei vocali nuovi.</p></div>
        <button type="button" class="switch" role="switch" aria-checked="${r.enabled}" aria-labelledby="set-auto" data-act="toggle-auto"><span></span></button></div>
      <p class="set-note${r.enabled && !r.has_key ? ' warn' : ''}">${note}</p>${ask}${flash('auto')}</section>`;
  }

  function reviewStatsCard(st, err) {
    if (!st) return '';
    const rows = [
      ['Vocali rivisti', `${fmtNum(st.done)}${st.transcribed ? ` di ${fmtNum(st.transcribed)}` : ''}`],
      ['Correzioni', fmtNum(st.fixes)],
      ['Punti incerti', fmtNum(st.doubts)],
      ...(st.failed ? [['Non riusciti (resta il testo di Whisper)', fmtNum(st.failed)]] : []),
      ['Spesa con l\'API finora', usd(st.cost_usd)],
    ];
    return `<section class="card set" aria-labelledby="set-stats"><h2 id="set-stats">Andamento</h2>
      <div class="set-rows">${rows.map(([a, b]) => `<div class="stat-row"><span>${a}</span><b>${b}</b></div>`).join('')}</div>
      ${st.queued ? `<p class="set-note">${plural(st.queued, 'vocale', 'vocali')} in revisione in questo momento.</p>` : ''}
      ${err ? `<p class="set-note err">Ultima revisione non riuscita: ${esc(err)}</p>` : ''}
      <p class="set-note">La spesa è una stima calcolata sui token: quella vera è nella Console di Anthropic, alla voce Billing.</p></section>`;
  }

  function renderSettings(focusSel) {
    const d = conf.data;
    const r = d.review;
    content.innerHTML = `<section class="card dayhead" aria-labelledby="view-title"><div class="dh-title">
        <h1 id="view-title">Impostazioni</h1><p>Revisione delle trascrizioni con Claude</p></div></section>`
      + keyCard(r) + modelCard(r, d.stats && d.stats.month_cost) + effortCard(r)
      + autoCard(r, d.stats && d.stats.left_behind) + reviewStatsCard(d.stats, d.review_error);
    const el = focusSel ? $(focusSel, content) : null;
    if (el) el.focus();
  }

  async function showSettings() {
    const seq = ++state.seq;
    enterView('settings');
    state.current = null;
    if (!state.calYm) state.calYm = state.yms[state.yms.length - 1];   // aperta direttamente: ultimo mese
    renderSide();
    document.title = 'Impostazioni · Trascrittore';
    busy(true);
    let d;
    try { d = await api('settings.php'); } catch (e) { if (seq === state.seq) showError(e.message); return; }
    if (seq !== state.seq) return;
    conf.data = d;
    conf.editKey = !d.review.has_key;
    conf.flash = null;
    renderSettings();
    busy(false);
    window.scrollTo(0, 0);
  }

  async function saveSettings(data, where, okText, focusSel) {
    try {
      conf.data = await apiPost('settings.php', data);
      conf.flash = { where, text: okText };
      if (where === 'key') conf.editKey = !conf.data.review.has_key;
    } catch (e) {
      conf.flash = { where, text: e.message, err: true };
    }
    if (state.view !== 'settings') return;
    renderSettings(conf.flash.err && where === 'key' && conf.editKey ? '#key-input' : focusSel);
    announce(conf.flash.text);
  }

  content.addEventListener('submit', (ev) => {
    if (state.view !== 'settings' || ev.target.id !== 'key-form') return;
    ev.preventDefault();
    const input = $('#key-input', content);
    const key = input.value.trim();
    if (!key) { input.focus(); return; }
    input.value = '';
    saveSettings({ api_key: key }, 'key', 'Chiave salvata.', '[data-act="edit-key"]');
  });

  content.addEventListener('change', (ev) => {
    if (state.view !== 'settings' || ev.target.name !== 'model') return;
    saveSettings({ model: ev.target.value }, 'model', 'Salvato.', `input[name="model"][value="${ev.target.value}"]`);
  });

  content.addEventListener('click', (ev) => {
    if (state.view !== 'settings' || !conf.data) return;
    const eff = ev.target.closest('[data-effort]');
    if (eff) {
      if (eff.dataset.effort !== conf.data.review.effort) {
        saveSettings({ effort: eff.dataset.effort }, 'effort', 'Salvato.', `[data-effort="${eff.dataset.effort}"]`);
      }
      return;
    }
    const act = ev.target.closest('[data-act]');
    if (!act) return;
    if (act.dataset.act === 'edit-key' || act.dataset.act === 'cancel-key') {
      conf.editKey = act.dataset.act === 'edit-key';
      conf.flash = null;
      renderSettings(conf.editKey ? '#key-input' : '[data-act="edit-key"]');
    } else if (act.dataset.act === 'remove-key') {
      if (window.confirm('Togliere la chiave? Finché non ne metti un\'altra, Claude non rivede niente.')) {
        saveSettings({ remove_key: true }, 'key', 'Chiave tolta.', '#key-input');
      }
    } else if (act.dataset.act === 'toggle-auto') {
      const on = !conf.data.review.enabled;
      saveSettings({ enabled: on }, 'auto', on ? 'Revisione automatica attivata.' : 'Revisione automatica spenta.',
        '[data-act="toggle-auto"]');
    } else if (act.dataset.act === 'catch-up') {
      saveSettings({ catch_up: true }, 'auto', 'Claude li rivede al prossimo giro, entro un\'ora.', '[data-act="toggle-auto"]');
    } else if (act.dataset.act === 'leave') {
      saveSettings({ catch_up: false }, 'auto', 'Restano come li ha scritti Whisper.', '[data-act="toggle-auto"]');
    }
  });

  // ── Vista: ricerca ────────────────────────────────────────────────────────
  // Indirizzo: #/s/<parole>?k=voice&w=0,2&from=2025-04-01&to=2025-06-30&o=asc
  function parseSearch(raw) {
    const qi = raw.indexOf('?');
    let q = qi >= 0 ? raw.slice(0, qi) : raw;
    try { q = decodeURIComponent(q); } catch { /* lascia com'è */ }
    const p = new URLSearchParams(qi >= 0 ? raw.slice(qi + 1) : '');
    const w = p.get('w') || '';
    return {
      q: q.trim(),
      f: {
        k: ['text', 'voice'].includes(p.get('k')) ? p.get('k') : 'all',
        w: w === 'none' || /^\d{1,6}(,\d{1,6})*$/.test(w) ? w : '',
        from: validDay(p.get('from')), to: validDay(p.get('to')),
        o: p.get('o') === 'asc' ? 'asc' : 'desc',
      },
    };
  }

  function searchHash(q, f) {
    const p = new URLSearchParams();
    if (f.k !== 'all') p.set('k', f.k);
    if (f.w) p.set('w', f.w);
    if (f.from) p.set('from', f.from);
    if (f.to) p.set('to', f.to);
    if (f.o === 'asc') p.set('o', 'asc');
    const s = p.toString().replace(/%2C/g, ',');
    return '#/s/' + encodeURIComponent(q) + (s ? '?' + s : '');
  }

  function searchParams(q, f, page) {
    const p = { q, page };
    if (f.k !== 'all') p.k = f.k;
    if (f.w && f.w !== 'none') p.w = f.w;
    if (f.from) p.from = f.from;
    if (f.to) p.to = f.to;
    if (f.o === 'asc') p.o = 'asc';
    return p;
  }

  const filtersActive = (f) => f.k !== 'all' || !!f.w || !!f.from || !!f.to;

  function applyFilter(patch) {
    const s = state.search;
    if (!s) return;
    location.hash = searchHash(s.q, { ...s.f, ...patch });
  }

  function renderFilters() {
    const f = state.search.f;
    if (state.sideMode !== 'search') {
      side.setAttribute('aria-label', 'Filtri della ricerca');
      $('#side-title').textContent = 'Filtri';
      const first = state.days[0].day;
      const last = state.days[state.days.length - 1].day;
      const people = (state.data.senders || []).map((p) => `<label class="person">
          <input type="checkbox" value="${p.key}" checked>
          <span class="av ${colorClass(p.key)}" aria-hidden="true">${esc(initial(p.name))}</span>
          <span class="pname">${esc(p.name)}</span><span class="cnt" data-key="${p.key}"></span></label>`).join('');
      sideBody.innerHTML = `<section class="card filters" aria-label="Filtri della ricerca">
        <div><h2 class="label-caps" id="f-kind">Tipo</h2>
          <div class="seg" role="group" aria-labelledby="f-kind">
            <button type="button" data-k="all">Tutto</button><button type="button" data-k="text">Testi</button><button type="button" data-k="voice">Vocali</button>
          </div></div>
        ${people ? `<fieldset class="people"><legend class="label-caps">Persone</legend>${people}</fieldset>` : ''}
        <div class="period"><h2 class="label-caps">Periodo</h2>
          <label for="f-from">Dal</label><input id="f-from" type="date" min="${first}" max="${last}">
          <label for="f-to">Al</label><input id="f-to" type="date" min="${first}" max="${last}">
        </div>
        <button type="button" class="linkbtn" id="f-reset">Azzera i filtri</button>
      </section>`;
      state.sideMode = 'search';
    }
    $$('.seg button', sideBody).forEach((b) => b.setAttribute('aria-pressed', String(b.dataset.k === f.k)));
    const sel = f.w === 'none' ? new Set() : f.w ? new Set(f.w.split(',')) : null;
    $$('.person input', sideBody).forEach((i) => { i.checked = !sel || sel.has(i.value); });
    const fromEl = $('#f-from');
    const toEl = $('#f-to');
    if (document.activeElement !== fromEl) fromEl.value = f.from;
    if (document.activeElement !== toEl) toEl.value = f.to;
    $('#f-reset').hidden = !filtersActive(f);
  }

  function updateCounts(by) {
    $$('.cnt', sideBody).forEach((el) => {
      const n = by[el.dataset.key] || 0;
      el.innerHTML = `${fmtNum(n)}<span class="sr"> ${n === 1 ? 'risultato' : 'risultati'}</span>`;
    });
  }

  function searchHead(q, f, total) {
    const where = f.k === 'text' ? 'Solo nei messaggi scritti' : f.k === 'voice' ? 'Solo nei vocali trascritti'
      : 'Nei messaggi scritti e nei vocali trascritti';
    const title = total ? `${plural(total, 'risultato', 'risultati')} per «${esc(q)}»` : `Nessun risultato per «${esc(q)}»`;
    return `<div class="shead"><div><h1 id="view-title">${title}</h1>
        <p>${where} · ${f.o === 'asc' ? 'prima i più vecchi' : 'prima i più recenti'}</p></div>
      <label class="sort">Ordina<select id="s-order">
        <option value="desc"${f.o !== 'asc' ? ' selected' : ''}>Più recenti</option>
        <option value="asc"${f.o === 'asc' ? ' selected' : ''}>Più vecchi</option></select></label></div>`;
  }

  function resultRow(x) {
    const cc = colorClass(x.sender_key);
    const k = KIND[x.kind];
    const chip = !k ? '' : `<span class="kchip">${ico(k.icon, 12)}${k.label}${isVoice(x.kind) ? ' ' + fmtDur(x.duration) : ''}</span>`;
    return `<a class="res" href="#/d/${x.day}/m${x.id}">
      <span class="av ${cc}" aria-hidden="true">${esc(initial(x.sender))}</span>
      <span class="res-body"><span class="res-head"><span class="name ${cc}">${esc(x.sender || '?')}</span>
        <time>${hm(x.time)}</time>${chip}${x.rv ? `<span class="kchip ai">${ico('sparkles', 12)}Rivisto dall'AI</span>` : ''}</span>
        <span class="res-snip">${x.html}</span></span></a>`;
  }

  function groupByDay(results) {
    const out = [];
    for (const x of results) {
      const g = out[out.length - 1];
      if (g && g.day === x.day) g.items.push(x); else out.push({ day: x.day, items: [x] });
    }
    return out;
  }

  const dayCard = (g) => `<section class="card rday" data-day="${g.day}" aria-label="${esc(fmtDayLong(g.day))}">
      <div class="rday-head"><h2>${esc(fmtDayLong(g.day))}</h2><a href="#/d/${g.day}">Apri il giorno</a></div>
      ${g.items.map(resultRow).join('')}</section>`;
  const moreButton = () => '<button type="button" class="btn more" id="more">Mostra altri risultati</button>';

  async function showSearch(q, f) {
    const seq = ++state.seq;
    enterView('search');
    state.current = null;
    const key = searchHash(q, f);
    state.search = { q, f, page: 0, key, by: {}, ready: false };
    qInput.value = q;
    syncClear();
    renderFilters();
    document.title = `${q} · Ricerca · Trascrittore`;
    const snap = state.searchSnap;
    state.searchSnap = null;
    if (snap && snap.key === key) {                  // ritorno dai risultati: stessa pagina, stesso punto
      state.search.page = snap.page;
      state.search.by = snap.by;
      updateCounts(snap.by || {});
      content.innerHTML = snap.html;
      state.search.ready = true;
      const more = $('#more', content);              // lasciata mentre ne caricava altri
      if (more) { more.disabled = false; more.textContent = 'Mostra altri risultati'; }
      busy(false);
      window.scrollTo(0, snap.y);
      return;
    }
    if (q.length < 2) { busy(false); content.innerHTML = noticeCard('Scrivi almeno due lettere per cercare.'); return; }
    busy(true);
    let r;
    try { r = await api('search.php', searchParams(q, f, 0)); } catch (e) { if (seq === state.seq) showError(e.message); return; }
    if (seq !== state.seq) return;
    state.search.by = r.by_sender || {};
    updateCounts(state.search.by);
    let html;
    if (f.w === 'none') {
      html = searchHead(q, f, 0) + noticeCard('Nessuna persona selezionata: scegline almeno una nei filtri.');
    } else if (!r.total) {
      html = searchHead(q, f, 0) + `<section class="card notice"><p>Prova con parole diverse o più corte.</p>`
        + (filtersActive(f) ? '<p><button type="button" class="btn" data-reset>Azzera i filtri</button></p>' : '') + '</section>';
    } else {
      html = searchHead(q, f, r.total) + groupByDay(r.results).map(dayCard).join('') + (r.more ? moreButton() : '');
    }
    content.innerHTML = html;
    state.search.ready = true;
    busy(false);
    window.scrollTo(0, 0);
  }

  async function loadMore(btn) {
    const s = state.search;
    if (!s || btn.disabled) return;
    const seq = state.seq;
    btn.disabled = true;
    btn.textContent = 'Caricamento…';
    let r;
    try { r = await api('search.php', searchParams(s.q, s.f, s.page + 1)); } catch (e) {
      btn.disabled = false;
      btn.textContent = 'Riprova';
      return;
    }
    if (seq !== state.seq) return;
    s.page += 1;
    const before = $$('.res', content).length;
    const groups = groupByDay(r.results);
    const lastCard = $$('.rday', content).pop();
    if (groups.length && lastCard && lastCard.dataset.day === groups[0].day) {
      lastCard.insertAdjacentHTML('beforeend', groups.shift().items.map(resultRow).join(''));
    }
    btn.insertAdjacentHTML('beforebegin', groups.map(dayCard).join(''));
    if (r.more) { btn.disabled = false; btn.textContent = 'Mostra altri risultati'; } else { btn.remove(); }
    const firstNew = $$('.res', content)[before];
    if (firstNew) firstNew.focus({ preventScroll: true });
  }

  // ── Archivio vuoto ────────────────────────────────────────────────────────
  function renderEmpty() {
    enterView('day');
    body.classList.add('is-empty');
    sideBody.innerHTML = '';
    content.innerHTML = `<section class="card notice"><h2>Archivio non ancora pubblicato</h2>
      <p>La prima sincronizzazione della chat parte dal Mac: appena i primi messaggi sono stati letti
      da Telegram compaiono qui, e i vocali si riempiono man mano che vengono trascritti.</p></section>`;
  }

  // ── Pannello laterale sul telefono ────────────────────────────────────────
  function openSide() {
    side.classList.add('open');
    $('#backdrop').hidden = false;
    sideToggle.setAttribute('aria-expanded', 'true');
    $('#topbar').inert = true;
    content.inert = true;
    body.classList.add('noscroll');
    $('#side-close').focus();
  }

  function closeSide(focus = 'toggle') {
    if (!side.classList.contains('open')) return;
    side.classList.remove('open');
    $('#backdrop').hidden = true;
    sideToggle.setAttribute('aria-expanded', 'false');
    $('#topbar').inert = false;
    content.inert = false;
    body.classList.remove('noscroll');
    if (focus === 'toggle') sideToggle.focus();
    else if (focus === 'content') content.focus({ preventScroll: true });
  }

  sideToggle.addEventListener('click', () => (side.classList.contains('open') ? closeSide() : openSide()));
  $('#side-close').addEventListener('click', () => closeSide());
  $('#backdrop').addEventListener('click', () => closeSide());
  mqMobile.addEventListener('change', () => closeSide(null));

  sideBody.addEventListener('click', (ev) => {
    const nav = ev.target.closest('[data-cal]');
    if (nav) { moveCal(Number(nav.dataset.cal)); return; }
    const seg = ev.target.closest('.seg button');
    if (seg) { applyFilter({ k: seg.dataset.k }); return; }
    if (ev.target.closest('#f-reset')) { applyFilter(NO_FILTERS); return; }
    if (ev.target.closest('a') && side.classList.contains('open')) closeSide('content');
  });

  sideBody.addEventListener('change', (ev) => {
    const el = ev.target;
    if (el.matches('.person input')) {
      const boxes = $$('.person input', sideBody);
      const on = boxes.filter((b) => b.checked).map((b) => b.value);
      applyFilter({ w: on.length === boxes.length ? '' : on.length ? on.join(',') : 'none' });
    } else if (el.id === 'f-from') {
      applyFilter({ from: validDay(el.value) });
    } else if (el.id === 'f-to') {
      applyFilter({ to: validDay(el.value) });
    }
  });

  // ── Revisione dell'AI: spiegazione delle correzioni e testo originale ─────
  const tip = document.createElement('div');
  tip.id = 'tip';
  tip.setAttribute('role', 'tooltip');
  tip.hidden = true;
  document.body.appendChild(tip);
  let tipFor = null;

  function hideTip() {
    if (!tipFor) return;
    tip.hidden = true;
    tipFor.removeAttribute('aria-describedby');
    tipFor = null;
  }

  function showTip(el) {
    if (tipFor === el) { hideTip(); return; }
    hideTip();
    const d = el.dataset;
    tip.innerHTML = el.classList.contains('fx')
      ? `<b>Whisper aveva scritto «${esc(d.o)}»</b>${d.r ? `<span>${esc(d.r)}</span>` : ''}`
      : `<b>Punto incerto</b>${d.d ? `<span>${esc(d.d)}</span>` : ''}`;
    tip.hidden = false;
    const r = el.getBoundingClientRect();
    const vw = document.documentElement.clientWidth;
    const w = tip.offsetWidth;
    const h = tip.offsetHeight;
    const left = Math.max(8, Math.min(r.left + r.width / 2 - w / 2, vw - w - 8));
    const above = r.bottom + h + 16 > window.innerHeight && r.top > h + 80;
    tip.style.left = `${left + window.scrollX}px`;
    tip.style.top = `${(above ? r.top - h - 8 : r.bottom + 8) + window.scrollY}px`;
    el.setAttribute('aria-describedby', 'tip');
    tipFor = el;
    announce(Array.from(tip.children, (x) => x.textContent).join('. '));
  }

  function toggleFixes(btn) {
    const text = $('.tr.rv', btn.closest('.voice'));
    const on = text.classList.toggle('show-fx');
    hideTip();
    for (const el of $$('.fx', text)) {              // da tastiera ci si passa solo quando si vedono
      if (on) el.setAttribute('role', 'button'); else el.removeAttribute('role');
      if (on) el.setAttribute('tabindex', '0'); else el.removeAttribute('tabindex');
    }
    btn.textContent = on ? 'Nascondi le correzioni' : 'Evidenzia le correzioni';
  }

  function toggleOriginal(btn) {
    const box = btn.closest('.voice');
    const showOrig = !$('.tr.rv', box).hidden;
    const fx = $('[data-fx]', box);
    hideTip();
    $('.tr.rv', box).hidden = showOrig;
    $('.tr.og', box).hidden = !showOrig;
    if (fx) fx.hidden = showOrig;                    // nel testo di Whisper non c'è niente da evidenziare
    btn.textContent = showOrig ? 'Testo rivisto' : 'Testo di Whisper';
  }

  document.addEventListener('click', (ev) => {
    if (tipFor && !ev.target.closest('.fx, .dub, #tip')) hideTip();
  });
  window.addEventListener('resize', hideTip);

  content.addEventListener('click', (ev) => {
    const mk = ev.target.closest('.show-fx .fx, .dub');
    if (mk) { showTip(mk); return; }
    const fx = ev.target.closest('[data-fx]');
    if (fx) { toggleFixes(fx); return; }
    const og = ev.target.closest('[data-og]');
    if (og) { toggleOriginal(og); return; }
    const more = ev.target.closest('#more');
    if (more) { loadMore(more); return; }
    if (ev.target.closest('[data-reset]')) { applyFilter(NO_FILTERS); return; }
    if (ev.target.closest('[data-retry]')) { if (state.days.length) route(); else init(); }
  });

  content.addEventListener('change', (ev) => {
    if (ev.target.id === 's-order') applyFilter({ o: ev.target.value === 'asc' ? 'asc' : 'desc' });
  });

  // ── Campo di ricerca ──────────────────────────────────────────────────────
  function syncClear() {
    const has = qInput.value.length > 0;
    $('#q-clear').hidden = !has;
    searchForm.classList.toggle('has-value', has);
  }

  qInput.addEventListener('input', syncClear);
  $('#q-clear').addEventListener('click', () => { qInput.value = ''; syncClear(); qInput.focus(); });

  searchToggle.addEventListener('click', () => {
    const open = !body.classList.contains('search-open');
    body.classList.toggle('search-open', open);
    searchToggle.setAttribute('aria-expanded', String(open));
    if (open) qInput.focus();
  });

  searchForm.addEventListener('submit', (ev) => {
    ev.preventDefault();
    const q = qInput.value.trim();
    if (q.length < 2 || !state.days.length) { qInput.focus(); return; }
    // una nuova ricerca dalla vista ricerca tiene i filtri; da un'altra vista parte pulita
    const keep = state.view === 'search' && state.search;
    const f = keep ? state.search.f : { ...NO_FILTERS, o: state.search ? state.search.f.o : 'desc' };
    location.hash = searchHash(q, f);
    if (mqMobile.matches) qInput.blur();
  });

  // ── Navigazione ───────────────────────────────────────────────────────────
  function route() {
    hideTip();
    const raw = location.hash.replace(/^#\/?/, '');
    let m;
    if ((m = raw.match(/^d\/(\d{4}-\d{2}-\d{2})(?:\/m(\d+))?$/))) return showDay(m[1], m[2] ? Number(m[2]) : null);
    if ((m = raw.match(/^m\/(\d{4}-\d{2})$/))) return showMonth(m[1]);
    if (raw === 'impostazioni') return showSettings();
    if (raw.startsWith('s/')) {
      const { q, f } = parseSearch(raw.slice(2));
      if (q) return showSearch(q, f);
    }
    const last = state.lastDay || state.days[state.days.length - 1].day;
    history.replaceState(null, '', '#/d/' + last);
    return showDay(last);
  }

  document.addEventListener('keydown', (ev) => {
    if (ev.key === 'Escape' && tipFor) { const el = tipFor; hideTip(); el.focus(); return; }
    if ((ev.key === 'Enter' || ev.key === ' ') && ev.target.matches && ev.target.matches('.show-fx .fx, .dub')) {
      ev.preventDefault();
      showTip(ev.target);
      return;
    }
    if (ev.key === 'Escape' && side.classList.contains('open')) { closeSide(); return; }
    if (ev.target.closest('input, textarea, select') || ev.metaKey || ev.ctrlKey || ev.altKey) return;
    if (ev.key === '/' && state.days.length) {
      ev.preventDefault();
      if (mqMobile.matches) body.classList.add('search-open');
      qInput.focus();
      qInput.select();
      return;
    }
    if ((ev.key === 'ArrowLeft' || ev.key === 'ArrowRight') && (state.view === 'day' || state.view === 'month')) {
      const target = ev.key === 'ArrowLeft' ? state.prev : state.next;
      if (target) location.hash = (state.view === 'day' ? '#/d/' : '#/m/') + target;
    }
  });

  // ── Avvio ─────────────────────────────────────────────────────────────────
  function ymRange(a, b) {
    const out = [];
    let [y, m] = a.split('-').map(Number);
    const [by, bm] = b.split('-').map(Number);
    while (y < by || (y === by && m <= bm)) {
      out.push(`${y}-${pad(m)}`);
      m += 1;
      if (m > 12) { m = 1; y += 1; }
    }
    return out;
  }

  async function init() {
    try {
      state.data = await api('calendar.php');
    } catch (e) {
      showError(e.message);
      return;
    }
    const data = state.data;
    renderSync();
    if (data.empty || !data.months.length) { renderEmpty(); return; }
    const title = (data.meta && data.meta.chat_title) || '';
    $('#chat-name').textContent = title;
    $('.slash').hidden = !title;
    state.days = data.months.flatMap((mo) => mo.days);
    state.dayMap = new Map(state.days.map((d) => [d.day, d]));
    state.monthMap = new Map(data.months.map((mo) => [mo.ym, mo]));
    state.yms = ymRange(data.months[0].ym, data.months[data.months.length - 1].ym);
    const counts = state.days.map((d) => d.n).sort((a, b) => a - b);
    state.cuts = [counts[Math.floor(counts.length / 3)] || 0, counts[Math.floor((counts.length * 2) / 3)] || 0];
    state.anyPending = state.days.some((d) => d.p > 0);
    window.addEventListener('hashchange', route);
    route();
  }

  init();
})();
