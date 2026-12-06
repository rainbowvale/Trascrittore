/* Trascrittore — interfaccia di lettura (JavaScript senza dipendenze). */
(() => {
  'use strict';

  const $ = (sel, el = document) => el.querySelector(sel);
  const content = $('#content');
  const calEl = $('#cal');
  const statusEl = $('#status');
  const side = $('#side');

  const state = { data: null, days: [], dayMap: new Map(), openMonths: new Set(), current: null, view: null };

  // ── Formattazione ─────────────────────────────────────────────────────────
  const pad = (n) => String(n).padStart(2, '0');
  const cap = (s) => s.charAt(0).toUpperCase() + s.slice(1);
  const utcDate = (day) => new Date(day + 'T12:00:00Z');
  const fmtDayShort = (day) => utcDate(day).toLocaleDateString('it-IT',
    { weekday: 'short', day: 'numeric', month: 'short', year: 'numeric', timeZone: 'UTC' });
  const fmtNum = (n) => Number(n || 0).toLocaleString('it-IT');
  const fmtDur = (secs) => {
    const s = Math.round(secs || 0);
    const h = Math.floor(s / 3600), m = Math.floor((s % 3600) / 60), x = s % 60;
    return h ? `${h}:${pad(m)}:${pad(x)}` : `${m}:${pad(x)}`;
  };
  const fmtHours = (secs) => {
    const m = Math.round((secs || 0) / 60);
    return m < 60 ? `${m} min` : `${Math.floor(m / 60)} h ${pad(m % 60)} min`;
  };
  const fmtWhen = (iso) => (iso ? new Date(iso).toLocaleString('it-IT',
    { day: 'numeric', month: 'short', year: 'numeric', hour: '2-digit', minute: '2-digit' }) : '—');
  const esc = (s) => String(s ?? '').replace(/[&<>"']/g,
    (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
  const linkify = (s) => esc(s).replace(/\bhttps?:\/\/[^\s<]+/g, (url) => {
    let trail = '';
    while (/[.,;:!?)\]]$/.test(url)) { trail = url.slice(-1) + trail; url = url.slice(0, -1); }
    return `<a href="${url}" target="_blank" rel="noopener noreferrer">${url}</a>${trail}`;
  });
  const colorClass = (key) => (key === null || key === undefined ? 'cx' : 'c' + (key % 8));
  const secsOf = (t) => { const [h, m, s] = t.split(':').map(Number); return h * 3600 + m * 60 + (s || 0); };

  // ── API ───────────────────────────────────────────────────────────────────
  async function api(path, params = {}) {
    const url = new URL('api/' + path, location.href);
    for (const [k, v] of Object.entries(params)) url.searchParams.set(k, v);
    const r = await fetch(url, { credentials: 'same-origin', headers: { Accept: 'application/json' } });
    if (r.status === 401) { location.reload(); throw new Error('Sessione scaduta: accedi di nuovo.'); }
    let j;
    try { j = await r.json(); } catch { throw new Error(`Risposta non valida dal server (${r.status})`); }
    if (!r.ok) throw new Error(j.error || `Errore ${r.status}`);
    return j;
  }

  const errorCard = (msg) => `<div class="card notice err">⚠️ ${esc(msg)}</div>`;
  const loading = (txt = 'Caricamento…') => { content.innerHTML = `<div class="loading">${esc(txt)}</div>`; };

  // ── Calendario ────────────────────────────────────────────────────────────
  function level(n) { return n >= 80 ? 4 : n >= 30 ? 3 : n >= 10 ? 2 : 1; }

  function renderCalendar() {
    const months = state.data.months.slice().reverse();     // il mese più recente in alto
    let html = '';
    let year = null;
    for (const mo of months) {
      const y = mo.ym.slice(0, 4);
      if (y !== year) { year = y; html += `<div class="cal-year">${y}</div>`; }
      const open = state.openMonths.has(mo.ym);
      html += `<div class="cal-month${open ? ' open' : ''}">
        <button type="button" class="cal-mhead" data-ym="${mo.ym}" aria-expanded="${open}">
          <span class="cal-mname">${esc(cap(mo.label.replace(/ \d{4}$/, '')))}</span>
          <span class="cal-mcount" title="${fmtNum(mo.n)} messaggi, ${fmtNum(mo.n_voice)} vocali">${fmtNum(mo.n)}${mo.n_pending ? ' ⏳' : ''}</span>
        </button>`;
      if (open) html += monthGrid(mo);
      html += '</div>';
    }
    calEl.innerHTML = html;
  }

  function monthGrid(mo) {
    const [y, m] = mo.ym.split('-').map(Number);
    const first = new Date(Date.UTC(y, m - 1, 1));
    const daysIn = new Date(Date.UTC(y, m, 0)).getUTCDate();
    const lead = (first.getUTCDay() + 6) % 7;               // settimana da lunedì
    const byDay = new Map(mo.days.map((d) => [Number(d.day.slice(8, 10)), d]));
    let g = '<div class="cal-grid">' + ['L', 'M', 'M', 'G', 'V', 'S', 'D'].map((w) => `<span class="cal-wd">${w}</span>`).join('');
    for (let i = 0; i < lead; i++) g += '<span class="cal-d blank"></span>';
    for (let d = 1; d <= daysIn; d++) {
      const info = byDay.get(d);
      const day = `${mo.ym}-${pad(d)}`;
      if (!info) { g += `<span class="cal-d none">${d}</span>`; continue; }
      const cur = day === state.current ? ' cur' : '';
      const pend = info.p ? ' pend' : '';
      const title = `${fmtNum(info.n)} messaggi${info.v ? `, ${info.v} vocali` : ''}${info.p ? `, ${info.p} da trascrivere` : ''}`;
      g += `<a class="cal-d l${level(info.n)}${cur}${pend}" href="#/d/${day}" title="${title}">${d}</a>`;
    }
    g += '</div>';
    g += `<div class="cal-mfoot"><a href="#/m/${mo.ym}">Riepilogo del mese</a></div>`;
    return g;
  }

  calEl.addEventListener('click', (ev) => {
    const btn = ev.target.closest('.cal-mhead');
    if (!btn) return;
    const ym = btn.dataset.ym;
    if (state.openMonths.has(ym)) state.openMonths.delete(ym); else state.openMonths.add(ym);
    renderCalendar();
  });
  calEl.addEventListener('click', (ev) => {
    if (ev.target.closest('a') && window.matchMedia('(max-width: 900px)').matches) setSide(false);
  });

  function setSide(open) {
    side.classList.toggle('open', open);
    $('#cal-toggle').setAttribute('aria-expanded', String(open));
  }
  $('#cal-toggle').addEventListener('click', () => setSide(!side.classList.contains('open')));

  // ── Messaggi ──────────────────────────────────────────────────────────────
  const KIND = {
    voice: ['🎙', 'Vocale'], video_note: ['📹', 'Videomessaggio'], audio: ['🎵', 'Audio'],
    photo: ['📷', 'Foto'], video: ['🎬', 'Video'], gif: ['🎞', 'GIF'], document: ['📎', 'File'],
    poll: ['📊', 'Sondaggio'], location: ['📍', 'Posizione'], contact: ['👤', 'Contatto'],
    dice: ['🎲', 'Dado'], other: ['✳️', 'Contenuto'],
  };

  function transcriptBlock(m) {
    switch (m.tstatus) {
      case 'done': return `<div class="tr">${linkify(m.transcript || '')}</div>`;
      case 'empty': return '<div class="tr muted">(nessun parlato riconoscibile)</div>';
      case 'failed': return '<div class="tr warn">⚠️ Trascrizione non riuscita</div>';
      default: return '<div class="tr muted">⏳ Trascrizione in arrivo…</div>';
    }
  }

  function mediaBlock(m) {
    const x = m.extra || {};
    const k = KIND[m.kind];
    if (m.kind === 'voice' || m.kind === 'video_note') {
      return `<div class="mtag">${k[0]} ${k[1]} · ${fmtDur(m.duration)}</div>` + transcriptBlock(m);
    }
    if (m.kind === 'sticker') return `<div class="sticker" title="Sticker">${esc(x.emoji || '🙂')}</div>`;
    if (m.kind === 'poll') {
      const opts = (x.options || []).map((o) => `<li>${esc(o)}</li>`).join('');
      return `<div class="mtag">${k[0]} ${k[1]}</div><div class="poll"><b>${esc(x.question || '')}</b><ul>${opts}</ul></div>`;
    }
    if (m.kind === 'location') {
      const label = [x.title, x.address].filter(Boolean).join(', ');
      const map = (x.lat != null && x.lon != null)
        ? ` · <a href="https://www.openstreetmap.org/?mlat=${encodeURIComponent(x.lat)}&amp;mlon=${encodeURIComponent(x.lon)}#map=16/${encodeURIComponent(x.lat)}/${encodeURIComponent(x.lon)}" target="_blank" rel="noopener noreferrer">mappa</a>` : '';
      return `<div class="mtag">${k[0]} ${k[1]}${label ? ': ' + esc(label) : ''}${map}</div>`;
    }
    if (!k) return '';
    let detail = '';
    if (m.kind === 'audio' && x.title) detail = ` «${esc(x.title)}»`;
    else if ((m.kind === 'document' || m.kind === 'audio') && x.name) detail = ` «${esc(x.name)}»`;
    else if (m.kind === 'contact' && x.name) detail = `: ${esc(x.name)}`;
    else if (m.kind === 'dice') detail = ` ${esc(x.emoji || '')} ${esc(x.value ?? '')}`;
    else if (m.kind === 'video' && m.duration) detail = ` · ${fmtDur(m.duration)}`;
    else if (m.kind === 'other' && x.type) detail = ` (${esc(x.type)})`;
    return `<div class="mtag">${k[0]} ${k[1]}${detail}</div>`;
  }

  function renderMsg(m, replies, showName) {
    const time = m.time.slice(0, 5);
    if (m.kind === 'service') {
      return `<div class="msg svc" id="m${m.id}"><span>${esc(m.sender || '')} ${esc(m.text || '')}</span> <span class="time">${time}</span></div>`;
    }
    let inner = '';
    if (m.reply_to) {
      const r = replies[m.reply_to];
      if (r) {
        const snip = r.snip || (KIND[r.kind] ? KIND[r.kind][1] : '');
        inner += `<a class="reply ${colorClass(r.sender_key)}" href="#/d/${r.day}/m${m.reply_to}"><b>${esc(r.sender)}</b> ${esc(snip)}</a>`;
      } else {
        inner += '<span class="reply muted">in risposta a un messaggio precedente</span>';
      }
    }
    if (m.fwd) inner += `<div class="fwd">↪ Inoltrato da ${esc(m.fwd)}</div>`;
    inner += mediaBlock(m);
    if (m.text) inner += `<div class="txt">${linkify(m.text)}</div>`;
    return `<div class="msg ${colorClass(m.sender_key)} k-${m.kind}${showName ? ' first' : ''}" id="m${m.id}">`
      + (showName ? `<div class="who">${esc(m.sender || '?')}</div>` : '')
      + `<div class="bubble">${inner}<span class="time" title="${esc(m.time)}">${time}${m.edited ? ' · modificato' : ''}</span></div></div>`;
  }

  // ── Viste ─────────────────────────────────────────────────────────────────
  function exportLinks(day) {
    const ym = day.slice(0, 7);
    const mo = state.data.months.find((x) => x.ym === ym);
    const ml = mo ? cap(mo.label) : ym;
    return `<div class="exports">
      <span>Scarica il giorno</span> <a href="api/export.php?day=${day}&amp;format=txt">TXT</a>
      <a href="api/export.php?day=${day}&amp;format=docx">Word</a>
      <span class="sep">·</span>
      <span>${esc(ml)}</span> <a href="api/export.php?month=${ym}&amp;format=txt">TXT</a>
      <a href="api/export.php?month=${ym}&amp;format=md">MD</a>
      <a href="api/export.php?month=${ym}&amp;format=docx">Word</a>
    </div>`;
  }

  async function showDay(day, focusId) {
    state.view = 'day';
    state.current = day;
    state.openMonths.add(day.slice(0, 7));
    renderCalendar();
    loading();
    let d;
    try { d = await api('day.php', { d: day }); } catch (e) { content.innerHTML = errorCard(e.message); return; }
    if (state.current !== day) return;               // nel frattempo si è cliccato altro
    const st = d.stats || { n: 0, n_voice: 0, voice_secs: 0, n_pending: 0 };
    const sub = [`${fmtNum(st.n)} messaggi`];
    if (st.n_voice) sub.push(`${fmtNum(st.n_voice)} vocali (${fmtHours(st.voice_secs)})`);
    if (st.n_pending) sub.push(`⏳ ${fmtNum(st.n_pending)} da trascrivere`);
    let html = `<section class="card dayhead">
      <a class="nav${d.prev ? '' : ' off'}" ${d.prev ? `href="#/d/${d.prev}"` : 'aria-disabled="true"'} title="Giorno precedente (←)" aria-label="Giorno precedente">‹</a>
      <div class="dh-mid"><h2>${esc(cap(d.label))}</h2><div class="sub">${sub.join(' · ')}</div></div>
      <a class="nav${d.next ? '' : ' off'}" ${d.next ? `href="#/d/${d.next}"` : 'aria-disabled="true"'} title="Giorno successivo (→)" aria-label="Giorno successivo">›</a>
    </section>`;
    if (!d.messages.length) {
      html += '<section class="card notice">Nessun messaggio in questo giorno.</section>';
      content.innerHTML = html;
      state.prev = d.prev; state.next = d.next;
      return;
    }
    html += exportLinks(day) + '<section class="card msgs">';
    let prevKey = Symbol('none');
    let prevT = -1e9;
    for (const m of d.messages) {
      const t = secsOf(m.time);
      const showName = m.kind !== 'service' && (m.sender_key !== prevKey || t - prevT > 600);
      html += renderMsg(m, d.replies || {}, showName);
      prevKey = m.kind === 'service' ? Symbol('svc') : m.sender_key;
      prevT = t;
    }
    html += '</section>';
    content.innerHTML = html;
    state.prev = d.prev; state.next = d.next;
    const target = focusId ? document.getElementById('m' + focusId) : null;
    if (target) {
      target.classList.add('focus');
      target.scrollIntoView({ block: 'center' });
    } else {
      window.scrollTo(0, 0);
    }
  }

  function showMonth(ym) {
    state.view = 'month';
    const mo = state.data.months.find((x) => x.ym === ym);
    state.openMonths.add(ym);
    state.current = null;
    renderCalendar();
    if (!mo) { content.innerHTML = '<section class="card notice">Nessun messaggio in questo mese.</section>'; return; }
    const rows = mo.days.map((d) => `<tr>
        <td><a href="#/d/${d.day}">${esc(cap(fmtDayShort(d.day)))}</a></td>
        <td class="num">${fmtNum(d.n)}</td><td class="num">${d.v ? fmtNum(d.v) : ''}</td>
        <td class="num">${d.p ? '⏳ ' + fmtNum(d.p) : ''}</td></tr>`).join('');
    content.innerHTML = `<section class="card dayhead"><div class="dh-mid"><h2>${esc(cap(mo.label))}</h2>
      <div class="sub">${fmtNum(mo.n)} messaggi · ${fmtNum(mo.n_voice)} vocali (${fmtHours(mo.voice_secs)})${mo.n_pending ? ` · ⏳ ${fmtNum(mo.n_pending)} da trascrivere` : ''}</div></div></section>
      <div class="exports"><span>Scarica il mese</span>
        <a href="api/export.php?month=${ym}&amp;format=txt">TXT</a>
        <a href="api/export.php?month=${ym}&amp;format=md">MD</a>
        <a href="api/export.php?month=${ym}&amp;format=docx">Word</a></div>
      <section class="card"><table class="mtable"><thead><tr><th>Giorno</th><th class="num">Messaggi</th>
        <th class="num">Vocali</th><th class="num">In coda</th></tr></thead><tbody>${rows}</tbody></table></section>`;
    window.scrollTo(0, 0);
  }

  async function showSearch(q, page = 0) {
    state.view = 'search';
    state.current = null;
    $('#q').value = q;
    if (page === 0) loading('Ricerca…');
    let r;
    try { r = await api('search.php', { q, page }); } catch (e) { content.innerHTML = errorCard(e.message); return; }
    const items = r.results.map((x) => `<li><a class="res ${colorClass(x.sender_key)}" href="#/d/${x.day}/m${x.id}">
        <div class="rmeta">${esc(cap(fmtDayShort(x.day)))} · ${x.time.slice(0, 5)} · <b>${esc(x.sender || '')}</b>${KIND[x.kind] ? ' · ' + KIND[x.kind][0] : ''}</div>
        <div class="rsnip">${x.html}</div></a></li>`).join('');
    const more = r.more ? `<button type="button" class="btn more" data-page="${page + 1}">Altri risultati</button>` : '';
    if (page === 0) {
      content.innerHTML = `<section class="card dayhead"><div class="dh-mid"><h2>Ricerca: «${esc(q)}»</h2>
        <div class="sub">${r.total ? fmtNum(r.total) + (r.total === 1 ? ' messaggio trovato' : ' messaggi trovati') : 'Nessun risultato'} · i più recenti per primi</div></div></section>
        ${r.total ? `<section class="card"><ol class="results">${items}</ol>${more}</section>` : ''}`;
      window.scrollTo(0, 0);
    } else {
      const list = $('.results', content);
      list.insertAdjacentHTML('beforeend', items);
      const btn = $('.more', content);
      if (btn) btn.remove();
      if (more) list.insertAdjacentHTML('afterend', more);
    }
  }

  content.addEventListener('click', (ev) => {
    const btn = ev.target.closest('.more');
    if (btn) showSearch($('#q').value.trim(), Number(btn.dataset.page));
  });

  $('#search-form').addEventListener('submit', (ev) => {
    ev.preventDefault();
    const q = $('#q').value.trim();
    if (q.length >= 2) location.hash = '#/s/' + encodeURIComponent(q);
  });

  function renderEmpty() {
    content.innerHTML = `<section class="card notice">
      <h2>Archivio non ancora pubblicato</h2>
      <p>La prima sincronizzazione della chat parte dal Mac: appena i primi messaggi sono stati letti
      da Telegram compaiono qui, e i vocali si riempiono man mano che vengono trascritti.</p></section>`;
  }

  function renderStatus(meta) {
    if (!meta) { statusEl.textContent = 'Archivio non ancora pubblicato.'; return; }
    const t = meta.totals || {};
    const synced = meta.last_sync_at ? new Date(meta.last_sync_at) : null;
    const stale = !synced || Date.now() - synced.getTime() > 36 * 3600 * 1000;
    const parts = [`Aggiornato il ${fmtWhen(meta.last_sync_at)}`, `${fmtNum(t.n)} messaggi`,
      `${fmtNum(t.n_voice)} vocali (${fmtNum(t.t_done)} trascritti${t.t_pending ? `, ${fmtNum(t.t_pending)} in coda` : ''})`];
    let warn = '';
    if (meta.last_error) warn = `⚠️ Ultimo aggiornamento non riuscito: ${meta.last_error}`;
    else if (stale) warn = '⚠️ Nessun aggiornamento da più di un giorno: il Mac è stato spento?';
    statusEl.className = 'status' + (warn ? ' warn' : '');
    statusEl.innerHTML = (warn ? `<div>${esc(warn)}</div>` : '') + `<div>${esc(parts.join(' · '))}</div>`;
  }

  // ── Navigazione ───────────────────────────────────────────────────────────
  function route() {
    const h = decodeURIComponent(location.hash.replace(/^#\/?/, ''));
    let m;
    if ((m = h.match(/^d\/(\d{4}-\d{2}-\d{2})(?:\/m(\d+))?$/))) return showDay(m[1], m[2] ? Number(m[2]) : null);
    if ((m = h.match(/^m\/(\d{4}-\d{2})$/))) return showMonth(m[1]);
    if ((m = h.match(/^s\/(.+)$/s))) return showSearch(m[1]);
    const last = state.days[state.days.length - 1];
    if (!last) return renderEmpty();
    history.replaceState(null, '', '#/d/' + last.day);
    return showDay(last.day);
  }
  window.addEventListener('hashchange', route);

  document.addEventListener('keydown', (ev) => {
    if (ev.target.closest('input, textarea, select') || ev.metaKey || ev.ctrlKey || ev.altKey) return;
    if (ev.key === '/') { ev.preventDefault(); $('#q').focus(); return; }
    if (state.view !== 'day') return;
    if (ev.key === 'ArrowLeft' && state.prev) location.hash = '#/d/' + state.prev;
    if (ev.key === 'ArrowRight' && state.next) location.hash = '#/d/' + state.next;
  });

  async function init() {
    try {
      state.data = await api('calendar.php');
    } catch (e) {
      content.innerHTML = errorCard(e.message);
      return;
    }
    if (state.data.empty) { renderEmpty(); renderStatus(null); return; }
    $('#chat-name').textContent = state.data.meta.chat_title || '';
    state.days = state.data.months.flatMap((mo) => mo.days);
    renderStatus(state.data.meta);
    route();
  }

  init();
})();
