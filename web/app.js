'use strict';

// ---------------------------------------------------------------- helpers --
const $  = (s, r = document) => r.querySelector(s);
const $$ = (s, r = document) => [...r.querySelectorAll(s)];
const el = (t, cls, txt) => { const n = document.createElement(t);
  if (cls) n.className = cls; if (txt != null) n.textContent = txt; return n; };

const fmt = (v, d = 2) => (v == null || Number.isNaN(v)) ? '—' : Number(v).toFixed(d);
const money = (v, d = 2) => v == null ? '—' :
  (v < 0 ? '-$' : '$') + Math.abs(v).toLocaleString('en-US', { minimumFractionDigits: d, maximumFractionDigits: d });
const signed = (v, d = 2) => v == null ? '—' : (v >= 0 ? '+' : '') + fmt(v, d);
const cls = v => v == null ? '' : v > 0 ? 'up' : v < 0 ? 'down' : '';

function toast(msg, kind = 'info', ms = 4200) {
  const t = el('div', 'toast ' + kind, msg);
  $('#toast').append(t);
  setTimeout(() => { t.style.opacity = '0'; setTimeout(() => t.remove(), 250); }, ms);
}

async function api(path, opts = {}) {
  const res = await fetch(path, {
    headers: { 'Content-Type': 'application/json' }, ...opts,
    body: opts.body ? JSON.stringify(opts.body) : undefined,
  });
  const data = await res.json().catch(() => ({ error: res.statusText }));
  if (!res.ok) throw new Error(data.detail || data.error || `HTTP ${res.status}`);
  return data;
}

function confirmModal(title, html, okLabel = 'Confirm', requirePhrase = null) {
  return new Promise(resolve => {
    $('#mTitle').textContent = title;
    $('#mBody').innerHTML = html +
      (requirePhrase ? `<p class="dim" style="margin:12px 0 0">Type <b>${requirePhrase}</b> to confirm:</p>
       <input class="confirm-input" id="mPhrase" autocomplete="off">` : '');
    const ok = $('#mOk'); ok.textContent = okLabel;
    const phrase = $('#mPhrase');
    if (requirePhrase) { ok.disabled = true;
      phrase.addEventListener('input', () => ok.disabled = phrase.value.trim().toUpperCase() !== requirePhrase); }
    else ok.disabled = false;
    $('#modalBg').classList.add('on');
    if (phrase) phrase.focus();
    const done = v => { $('#modalBg').classList.remove('on');
      ok.onclick = null; $('#mCancel').onclick = null; resolve(v); };
    ok.onclick = () => done(true);
    $('#mCancel').onclick = () => done(false);
    $('#modalBg').onclick = e => { if (e.target === $('#modalBg')) done(false); };
  });
}

// ------------------------------------------------------------------ state --
const S = {
  symbol: 'SPY', strategies: [], strategy: null,
  expirations: [], pickedExps: [], chain: null, spot: null,
  strikes: [], activeSlot: 0, fields: 'quote', width: 12,
  preview: null, busy: false,
  custom: false, customLegs: [],
};


// ---------------------------------------------------------- autocomplete --
// Tab completes to the highlighted row (or the common prefix when nothing is
// highlighted yet), arrows move, Enter accepts, Escape dismisses. Mouse works
// throughout — this augments typing rather than replacing it.
function attachAutocomplete(opts) {
  const input = $(opts.input), list = $(opts.list);
  let items = [], cur = -1, open = false, seq = 0;

  const close = () => { open = false; cur = -1; list.classList.remove('on'); };

  function draw() {
    if (!items.length) { close(); return; }
    list.innerHTML = items.map((it, i) => `
      <div class="ac-item ${i === cur ? 'cur' : ''}" data-i="${i}">
        <span class="s">${hl(it.label, input.value)}</span>
        <span class="n">${it.detail || ''}</span>
        <span class="t">${it.tag || ''}</span>
      </div>`).join('') +
      `<div class="ac-hint">↑↓ move · Tab complete · Enter select · Esc close</div>`;
    open = true; list.classList.add('on');
    $$('.ac-item', list).forEach(el => {
      el.onmousedown = e => { e.preventDefault(); pick(+el.dataset.i); };
      el.onmouseenter = () => { cur = +el.dataset.i; paint(); };
    });
  }
  function paint() {
    $$('.ac-item', list).forEach(el => el.classList.toggle('cur', +el.dataset.i === cur));
    const el = $(`.ac-item.cur`, list);
    if (el) el.scrollIntoView({ block: 'nearest' });
  }
  function hl(text, q) {
    q = (q || '').trim();
    if (!q) return text;
    const i = text.toUpperCase().indexOf(q.toUpperCase());
    return i < 0 ? text
      : text.slice(0, i) + '<mark>' + text.slice(i, i + q.length) + '</mark>' + text.slice(i + q.length);
  }
  function pick(i) {
    const it = items[i];
    if (!it) return;
    input.value = it.value;
    close();
    opts.onPick(it);
  }
  // Longest common prefix — the classic shell behaviour when several match.
  function commonPrefix() {
    if (!items.length) return null;
    let pre = items[0].value;
    for (const it of items) {
      let j = 0;
      while (j < pre.length && j < it.value.length &&
             pre[j].toUpperCase() === it.value[j].toUpperCase()) j++;
      pre = pre.slice(0, j);
      if (!pre) break;
    }
    return pre;
  }

  async function refresh() {
    const my = ++seq;
    const res = await opts.fetch(input.value);
    if (my !== seq) return;              // a newer keystroke already won
    items = res;
    cur = items.length ? 0 : -1;
    draw();
  }

  input.addEventListener('input', refresh);
  input.addEventListener('focus', refresh);
  input.addEventListener('blur', () => setTimeout(close, 120));
  input.addEventListener('keydown', e => {
    if (e.key === 'ArrowDown' || e.key === 'ArrowUp') {
      e.preventDefault();
      if (!open) { refresh(); return; }
      cur = e.key === 'ArrowDown'
        ? (cur + 1) % items.length
        : (cur - 1 + items.length) % items.length;
      paint();
    } else if (e.key === 'Tab') {
      if (!open || !items.length) return;
      e.preventDefault();
      const pre = commonPrefix();
      // If the typed text is already the shared prefix, Tab takes the highlight.
      if (pre && pre.length > input.value.length) { input.value = pre; refresh(); }
      else pick(cur < 0 ? 0 : cur);
    } else if (e.key === 'Enter') {
      if (open && items.length) { e.preventDefault(); pick(cur < 0 ? 0 : cur); }
      else opts.onPick({ value: input.value });
    } else if (e.key === 'Escape') {
      close();
    }
  });
  return { refresh, close };
}

// ------------------------------------------------------------------ boot --
async function boot() {
  $('#themeBtn').onclick = () => {
    const nowLight = document.documentElement.dataset.theme === 'light';
    document.documentElement.dataset.theme = nowLight ? 'dark' : 'light';
    localStorage.setItem('theme', nowLight ? 'dark' : 'light');
    if (S.preview) renderAnalysis(S.preview);
  };
  try { const t = localStorage.getItem('theme'); if (t) document.documentElement.dataset.theme = t; } catch {}

  $$('nav.tabs button').forEach(b => b.onclick = () => {
    $$('nav.tabs button').forEach(x => x.classList.toggle('on', x === b));
    $$('.view').forEach(v => v.classList.toggle('on', v.id === 'view-' + b.dataset.view));
    if (b.dataset.view === 'positions') loadPositions();
    if (b.dataset.view === 'orders') loadOrders();
    if (b.dataset.view === 'analytics') loadAnalytics();
    if (b.dataset.view === 'safety') loadGates().then(g => g && renderSafety(g));
    if (b.dataset.view === 'plugins') loadPlugins();
  });

  loadPlugins();
  $('#symIn').addEventListener('input', clearScreen);
  $('#refreshBtn').onclick = refreshAll;
  attachAutocomplete({
    input: '#symIn', list: '#symList',
    fetch: async q => {
      try {
        const r = await api(`/api/symbols?q=${encodeURIComponent(q.trim())}&limit=12`);
        return r.map(a => ({ value: a.symbol, label: a.symbol, detail: a.name,
                             tag: a.has_options ? 'opt' : '' }));
      } catch { return []; }
    },
    onPick: it => {
      const v = (it.value || '').trim().toUpperCase();
      if (!v || v === S.symbol) return;
      S.symbol = v; $('#symIn').value = v; loadSymbol();
    },
  });

  attachAutocomplete({
    input: '#stratIn', list: '#stratList',
    fetch: async q => {
      q = q.trim().toLowerCase();
      const custom = { value: 'Custom — pick any contracts', id: 'custom',
                       label: 'Custom — pick any contracts',
                       detail: 'click calls or puts directly; each click cycles buy → sell → clear',
                       tag: 'free' };
      const list = S.strategies
        .filter(st => !q || st.name.toLowerCase().includes(q) || st.id.includes(q) ||
                      st.group.toLowerCase().includes(q) || st.outlook.includes(q))
        .slice(0, 14)
        .map(st => ({ value: st.name, id: st.id, label: st.name,
                      detail: `${st.group} · ${st.outlook} · ${st.net}`,
                      tag: st.risk === 'undefined' ? '⚠' : `${st.strikes_needed}k` }));
      return (!q || 'custom'.includes(q)) ? [custom, ...list] : list;
    },
    onPick: it => { if (it.id) setStrategy(it.id); },
  });
  $('#widthSel').addEventListener('change', e => { S.width = +e.target.value; loadChain(); });
  $('#qtyIn').addEventListener('change', () => { if (S.preview) doPreview(); });
  $$('#fieldSeg button').forEach(b => b.onclick = () => {
    $$('#fieldSeg button').forEach(x => x.classList.toggle('on', x === b));
    S.fields = b.dataset.f; renderChain();
  });
  $('#clearSel').onclick = () => { S.strikes = []; S.customLegs = []; S.activeSlot = 0; S.preview = null;
    renderSlots(); renderChain(); $('#analysis').innerHTML = '<div class="empty">Pick contracts, then Preview.</div>'; };
  $('#previewBtn').onclick = doPreview;
  $('#sendBtn').onclick = doSend;
  $('#otypeSel').addEventListener('change', e =>
    $('#limitIn').disabled = e.target.value === 'market');
  $('#ordStatus').addEventListener('change', loadOrders);
  $('#cancelAllBtn').onclick = doCancelAll;
  $('#flattenBtn').onclick = doFlatten;
  $('#killBtn').onclick = doKill;
  $('#closeSelected').onclick = closeSelected;
  $('#posRefresh').onclick = loadPositions;
  ['posGroup', 'posFilter', 'posSort'].forEach(id =>
    $('#' + id).addEventListener('change', renderPositions));
  $('#anRefresh').onclick = loadAnalytics;
  $('#anPeriod').addEventListener('change', loadAnalytics);
  $('#plugReload').onclick = async () => {
    try { await api('/api/plugins/reload', { method: 'POST' });
      toast('Plugins reloaded', 'ok'); loadPlugins(); } catch (e) { toast(e.message, 'err'); }
  };

  document.addEventListener('keydown', e => {
    if (['INPUT', 'SELECT', 'TEXTAREA'].includes(e.target.tagName)) return;
    if (e.key === 'r') refreshAll();
    if (e.key === 'Escape') { $('#modalBg').classList.remove('on'); $('#authBg').classList.remove('on'); }
    if (e.key === 'K' && e.shiftKey) doKill();
    if (/^[1-4]$/.test(e.key) && S.strategy && +e.key <= S.strategy.strikes_needed) {
      S.activeSlot = +e.key - 1; renderSlots(); }
  });

  try {
    const sess = await api('/api/session');
    const b = $('#modeBadge');
    b.textContent = sess.mode; b.classList.toggle('live', !sess.paper);
    b.title = 'key ' + sess.key;
  } catch (e) { toast('Session: ' + e.message, 'err', 15000); }

  S.strategies = await api('/api/strategies').catch(() => []);
  buildStrategySelect();
  setStrategy('bull_call_spread');
  await refreshAll();
  await loadGates();
  setInterval(() => { loadAccount(); loadClock(); }, 30000);
  // Gates carry an expiry, so the badge must not go stale between refreshes.
  setInterval(loadGates, 5000);
}

function buildStrategySelect() {
  const sel = $('#stratSel'); sel.innerHTML = '';
  const groups = {};
  S.strategies.forEach(s => (groups[s.group] ||= []).push(s));
  for (const [g, list] of Object.entries(groups)) {
    const og = el('optgroup'); og.label = g;
    list.forEach(s => {
      const o = el('option', null, s.name + (s.risk === 'undefined' ? '  ⚠' : ''));
      o.value = s.id; og.append(o);
    });
    sel.append(og);
  }
}

function setStrategy(id) {
  if (id === 'custom') {
    S.custom = true; S.strategy = null; S.strikes = []; S.preview = null; S.score = null;
    $('#stratIn').value = 'Custom — pick any contracts';
    $('#stratHint').innerHTML =
      '<b>Custom</b> — click any call or put in the chain to add it as a leg. ' +
      'Each click cycles <b class="up">BUY</b> → <b class="down">SELL</b> → clear. ' +
      '<span class="dim">Up to 4 legs, one underlying. Set a per-leg ratio in the ticket.</span>';
    renderSlots(); renderChain();
    $('#analysis').innerHTML = '<div class="empty">Pick contracts, then Preview.</div>';
    return;
  }
  S.custom = false; S.customLegs = [];
  S.strategy = S.strategies.find(s => s.id === id) || null;
  if (!S.strategy) return;
  $('#stratSel').value = id;
  if ($('#stratIn') && document.activeElement !== $('#stratIn')) $('#stratIn').value = S.strategy.name;
  S.strikes = []; S.activeSlot = 0; S.preview = null;
  if (S.pickedExps.length > S.strategy.expiries_needed)
    S.pickedExps = S.pickedExps.slice(0, S.strategy.expiries_needed);
  const s = S.strategy;
  $('#stratHint').innerHTML =
    `<b>${s.name}</b> — ${s.description} ` +
    `<span class="dim">[${s.outlook} · ${s.net} · ${s.risk} risk · ` +
    `${s.strikes_needed} strike${s.strikes_needed > 1 ? 's' : ''}` +
    `${s.expiries_needed > 1 ? ' · 2 expirations' : ''}]</span>` +
    (s.risk === 'undefined' ? ' <span class="down">⚠ undefined risk</span>' : '');
  renderSlots(); renderExpChips(); renderChain();
  $('#analysis').innerHTML = '<div class="empty">Pick contracts, then Preview.</div>';
}

// ------------------------------------------------------------- data loads --
async function refreshAll() {
  await Promise.all([loadAccount(), loadClock(), loadSymbol(), loadGates()]);
  const view = $('nav.tabs button.on').dataset.view;
  if (view === 'positions') loadPositions();
  if (view === 'orders') loadOrders();
}

async function loadAccount() {
  try {
    const a = await api('/api/account');
    $('#acctStats').innerHTML = [
      ['Equity', money(a.equity, 2), ''],
      ['Day P/L', signed(a.day_pl), cls(a.day_pl)],
      ['Cash', money(a.cash, 0), ''],
      ['Options BP', money(a.options_buying_power, 0), ''],
      ['Lvl', a.options_trading_level ?? '—', ''],
    ].map(([k, v, c]) => `<div class="stat"><span class="k">${k}</span><span class="v mono ${c}">${v}</span></div>`).join('');
  } catch (e) { $('#acctStats').innerHTML = `<span class="down">${e.message}</span>`; }
}

async function loadClock() {
  try {
    const c = await api('/api/clock');
    const b = $('#clockBadge');
    b.textContent = c.is_open ? 'market open' : 'market closed';
    b.className = 'badge ' + (c.is_open ? 'open' : 'closed');
    b.title = c.is_open ? 'closes ' + new Date(c.next_close).toLocaleString()
                        : 'opens ' + new Date(c.next_open).toLocaleString();
  } catch {}
}

async function loadSymbol() {
  clearScreen();
  $('#chainSpin').innerHTML = '<span class="spin"></span>';
  try {
    S.expirations = await api(`/api/expirations?symbol=${S.symbol}`);
    const need = S.strategy?.expiries_needed || 1;
    S.pickedExps = S.expirations.slice(0, need).map(e => e.date);
    renderExpChips();
    await loadChain();
  } catch (e) {
    toast(e.message, 'err', 8000);
    $('#chainTbl').innerHTML = `<tbody><tr><td class="empty">${e.message}</td></tr></tbody>`;
  } finally { $('#chainSpin').innerHTML = ''; }
}

async function loadChain() {
  if (!S.pickedExps.length) return;
  $('#chainSpin').innerHTML = '<span class="spin"></span>';
  try {
    S.chain = await api(`/api/chain?symbol=${S.symbol}&expiration=${S.pickedExps[0]}&strikes=${S.width}`);
    S.spot = S.chain.underlying;
    // Outside RTH the underlying's book goes very wide; showing it unqualified
    // makes a $762 stock look like it is quoted 738/784.
    const sp = (S.spot.bid && S.spot.ask) ? (S.spot.ask - S.spot.bid) / S.spot.price : null;
    const book = sp == null ? ''
      : sp < 0.01 ? `<span class="dim">bid ${fmt(S.spot.bid)} / ask ${fmt(S.spot.ask)}</span>`
      : `<span class="dim" title="bid ${fmt(S.spot.bid)} / ask ${fmt(S.spot.ask)}">book wide (${(sp * 100).toFixed(1)}%)</span>`;
    $('#spotBox').innerHTML = `${S.symbol} <b>${fmt(S.spot.price)}</b> ${book}`;
    renderChain();
  } catch (e) {
    toast(e.message, 'err', 8000);
  } finally { $('#chainSpin').innerHTML = ''; }
}

// ----------------------------------------------------------- expiry chips --
function renderExpChips() {
  const box = $('#expChips'); box.innerHTML = '';
  const need = S.strategy?.expiries_needed || 1;
  S.expirations.forEach(e => {
    const idx = S.pickedExps.indexOf(e.date);
    const c = el('div', 'chip' + (idx === 0 ? ' on' : idx === 1 ? ' on2' : ''));
    c.innerHTML = `<div class="d">${e.date.slice(5)}</div><div class="dte">${e.dte}d ${e.weekday}</div>`;
    c.title = need > 1 ? 'Click to set near leg, shift-click for the far leg' : e.date;
    c.onclick = ev => {
      if (need === 1) S.pickedExps = [e.date];
      else {
        const slot = ev.shiftKey ? 1 : 0;
        const next = [...S.pickedExps]; next[slot] = e.date;
        if (next[0] === next[1]) { toast('The two legs need different expirations.', 'err'); return; }
        S.pickedExps = next.filter(Boolean);
      }
      S.preview = null; renderExpChips(); loadChain();
    };
    box.append(c);
  });
}

// ------------------------------------------------------------- slot panel --
function legsForRank(rank) {
  if (!S.strategy) return [];
  return S.strategy.legs.filter(l => l.strike_rank === rank);
}

function renderSlots() {
  const box = $('#slots'); box.innerHTML = '';

  if (S.custom) {
    if (!S.customLegs.length) {
      box.innerHTML = `<div class="empty" style="padding:16px">
        Click any call or put in the chain to add it.<br>
        <span class="dim">Each click cycles that contract:
        <b class="up">BUY</b> → <b class="down">SELL</b> → clear.</span></div>`;
    } else {
      const sorted = [...S.customLegs].sort((a, b) => a.symbol.localeCompare(b.symbol));
      box.innerHTML = sorted.map(l => {
        const occ = l.symbol.match(/^([A-Z]+)(\d{6})([CP])(\d{8})$/);
        const strike = occ ? (parseInt(occ[4], 10) / 1000).toFixed(2) : '';
        const exp = occ ? `20${occ[2].slice(0, 2)}-${occ[2].slice(2, 4)}-${occ[2].slice(4, 6)}` : '';
        return `<div class="slot filled">
          <span class="tag ${l.side}">${l.side.toUpperCase()}</span>
          <span style="flex:1">
            <b>${strike} ${l.type}</b>
            <span class="dim" style="font-size:11px"> ${exp}</span>
            <br><span class="dim mono" style="font-size:10px">${l.symbol}</span>
          </span>
          <input type="number" min="1" max="100" value="${l.ratio}" data-ratio="${l.symbol}"
                 title="leg ratio" style="width:54px">
          <button class="btn sm" data-drop="${l.symbol}" title="remove">✕</button>
        </div>`;
      }).join('');
      $$('[data-drop]', box).forEach(b => b.onclick = () => {
        S.customLegs = S.customLegs.filter(l => l.symbol !== b.dataset.drop);
        S.preview = null; renderSlots(); renderChain();
      });
      $$('[data-ratio]', box).forEach(inp => inp.onchange = () =>
        setLegRatio(inp.dataset.ratio, parseInt(inp.value, 10)));
    }
    const ready = S.customLegs.length > 0;
    $('#previewBtn').disabled = !ready;
    $('#sendBtn').disabled = !(ready && S.preview);
    return;
  }

  if (!S.strategy) return;
  const sorted = [...S.strikes].sort((a, b) => a - b);
  for (let i = 0; i < S.strategy.strikes_needed; i++) {
    const k = sorted[i];
    const d = el('div', 'slot' + (i === S.activeSlot ? ' active' : '') + (k != null ? ' filled' : ''));
    const legs = legsForRank(i).map(l =>
      `<span class="tag ${l.side}">${l.side === 'buy' ? 'BUY' : 'SELL'} ${l.ratio}×</span> ${l.type}` +
      (S.strategy.expiries_needed > 1 ? ` <span class="dim">(${S.pickedExps[l.expiry_rank]?.slice(5) ?? '?'})</span>` : '')
    ).join(' &nbsp;+&nbsp; ');
    d.innerHTML = `<span class="n">${i + 1}</span><span>${legs}</span>` +
      `<span class="px mono">${k != null ? fmt(k, 2) : '<span class="dim">click a strike</span>'}</span>`;
    d.onclick = () => { S.activeSlot = i; renderSlots(); renderChain(); };
    box.append(d);
  }
  const ready = S.strikes.length === S.strategy.strikes_needed &&
                S.pickedExps.length === S.strategy.expiries_needed;
  $('#previewBtn').disabled = !ready;
  $('#sendBtn').disabled = !(ready && S.preview);
}

// One click cycles a contract: unselected -> BUY -> SELL -> unselected.
function cycleContract(symbol, type) {
  const i = S.customLegs.findIndex(l => l.symbol === symbol);
  if (i < 0) {
    if (S.customLegs.length >= 4) {
      toast('Alpaca allows at most 4 legs. Clear one first.', 'err');
      return;
    }
    S.customLegs.push({ symbol, side: 'buy', ratio: 1, type });
  } else if (S.customLegs[i].side === 'buy') {
    S.customLegs[i].side = 'sell';
  } else {
    S.customLegs.splice(i, 1);
  }
  S.preview = null; S.score = null;
  $('#sendBtn').disabled = true;
  renderSlots(); renderChain();
}

function setLegRatio(symbol, ratio) {
  const l = S.customLegs.find(x => x.symbol === symbol);
  if (l) { l.ratio = Math.max(1, Math.min(100, ratio | 0)); S.preview = null;
           $('#sendBtn').disabled = true; renderSlots(); }
}

function assignStrike(k) {
  const next = [...S.strikes];
  if (next.includes(k)) {                       // clicking a chosen strike clears it
    next.splice(next.indexOf(k), 1);
  } else if (next.length < S.strategy.strikes_needed) {
    next.push(k);
  } else {
    const sorted = [...next].sort((a, b) => a - b);
    sorted[S.activeSlot] = k;
    next.length = 0; next.push(...sorted);
  }
  S.strikes = [...new Set(next)];
  const filled = S.strikes.length;
  S.activeSlot = filled < S.strategy.strikes_needed ? filled : Math.min(S.activeSlot, filled - 1);
  S.preview = null; $('#sendBtn').disabled = true;
  renderSlots(); renderChain();
}

// ----------------------------------------------------------- chain render --
// Greek names spelled out: the symbols are only obvious if you already know
// them, and this column header is often the first place someone meets them.
const FIELD_SETS = {
  quote:  [['bid', 'Bid', 2], ['ask', 'Ask', 2], ['mid', 'Mid', 2], ['last', 'Last', 2], ['iv', 'IV %', 1]],
  greeks: [['delta', 'Delta', 3], ['gamma', 'Gamma', 4], ['theta', 'Theta', 3],
           ['vega', 'Vega', 3], ['iv', 'IV %', 1]],
  all:    [['bid', 'Bid', 2], ['ask', 'Ask', 2], ['mid', 'Mid', 2], ['spread_pct', 'Spread %', 0],
           ['last', 'Last', 2], ['iv', 'IV %', 1], ['delta', 'Delta', 3], ['theta', 'Theta', 3]],
};

function renderChain() {
  const t = $('#chainTbl');
  if (!S.chain || !S.chain.rows.length) {
    t.innerHTML = '<tbody><tr><td class="empty">No chain data for this expiration.</td></tr></tbody>';
    return;
  }
  const F = FIELD_SETS[S.fields];
  const sorted = [...S.strikes].sort((a, b) => a - b);

  // Which side of the row does each chosen strike light up, and buy or sell?
  const marks = new Map();                      // strike -> {call:'buy'|'sell', put:...}
  sorted.forEach((k, rank) => {
    const m = marks.get(k) || {};
    legsForRank(rank).forEach(l => { m[l.type] = l.side; });
    if (!Object.keys(m).length) m.any = true;
    marks.set(k, m);
  });

  // Auto table layout hands all the slack width to the strike column, which
  // opens a gap beside it. Declare the columns explicitly instead.
  const strikeW = 7, dataW = (100 - strikeW) / (F.length * 2);
  const cols = `<colgroup>${
    Array(F.length).fill(`<col style="width:${dataW}%">`).join('')
  }<col style="width:${strikeW}%">${
    Array(F.length).fill(`<col style="width:${dataW}%">`).join('')
  }</colgroup>`;

  const head = `<thead><tr>
    <th class="side-c" colspan="${F.length}">CALLS</th>
    <th class="strike-h">Strike</th>
    <th class="side-p" colspan="${F.length}">PUTS</th>
  </tr><tr>
    ${F.map(f => `<th>${f[1]}</th>`).join('')}
    <th class="strike-h"></th>
    ${F.map(f => `<th>${f[1]}</th>`).join('')}
  </tr></thead>`;

  const cellsFor = (leg, side, row) => F.map(([key, , dp]) => {
    const v = leg ? leg[key] : null;
    const itm = side === 'c' ? row.itm_call : row.itm_put;
    const type = side === 'c' ? 'call' : 'put';
    let selCls = '';
    if (S.custom) {
      // In custom mode the selection is per CONTRACT, so the highlight follows
      // the exact cell that was clicked rather than the whole strike row.
      const picked = leg && S.customLegs.find(l => l.symbol === leg.symbol);
      selCls = picked ? (picked.side === 'buy' ? ' selb' : ' sels') : '';
    } else {
      const mk = marks.get(row.strike);
      selCls = mk ? (mk[type] === 'buy' ? ' selb' : mk[type] === 'sell' ? ' sels'
                    : mk.any ? ' sel' : '') : '';
    }
    const val = fmt(v, dp);
    const colored = key === 'delta' || key === 'theta' ? cls(v) : '';
    const sym = leg ? leg.symbol : '';
    return `<td class="${side}${itm ? ' itm' : ''}${selCls} ${colored}"` +
           ` data-k="${row.strike}" data-sym="${sym}" data-type="${type}">${val}</td>`;
  }).join('');

  const body = S.chain.rows.map(r => `<tr class="${r.is_atm ? 'atm' : ''}">
      ${cellsFor(r.call, 'c', r)}
      <td class="strike" data-k="${r.strike}">${fmt(r.strike, 2)}</td>
      ${cellsFor(r.put, 'p', r)}
    </tr>`).join('');

  t.innerHTML = cols + head + '<tbody>' + body + '</tbody>';
  $$('#chainTbl td[data-k]').forEach(td => {
    td.onclick = () => {
      if (S.custom) {
        // The strike column has no contract of its own; ignore it here.
        if (td.dataset.sym) cycleContract(td.dataset.sym, td.dataset.type);
      } else {
        assignStrike(parseFloat(td.dataset.k));
      }
    };
    if (S.custom && td.dataset.sym) {
      td.title = 'click: buy → sell → clear';
    }
  });
}

// ---------------------------------------------------------------- preview --
async function doPreview() {
  if (S.busy) return;
  if (!S.custom && !S.strategy) return;
  if (S.custom && !S.customLegs.length) return;
  S.busy = true; $('#previewBtn').disabled = true;
  $('#analysis').innerHTML = '<div class="empty"><span class="spin"></span> pricing…</div>';
  try {
    const body = S.custom
      ? { legs: S.customLegs.map(l => ({ symbol: l.symbol, side: l.side, ratio: l.ratio })),
          qty: +$('#qtyIn').value || 1 }
      : { strategy: S.strategy.id, symbol: S.symbol,
          strikes: [...S.strikes].sort((a, b) => a - b),
          expirations: [...S.pickedExps].sort(),
          qty: +$('#qtyIn').value || 1 };
    S.preview = await api('/api/preview', { method: 'POST', body });
    renderAnalysis(S.preview);
    api('/api/score', { method: 'POST', body })
      .then(sc => { S.score = sc; renderScorecard(sc); })
      .catch(() => {});
    const net = S.preview.analytics.net_per_spread;
    if (net != null && $('#otypeSel').value === 'limit' && !$('#limitIn').value)
      $('#limitIn').value = Math.abs(net).toFixed(2);
    $('#sendBtn').disabled = false;
  } catch (e) {
    S.preview = null;
    $('#analysis').innerHTML = `<div class="err-box">${e.message}</div>`;
  } finally { S.busy = false; $('#previewBtn').disabled = false; }
}

function renderAnalysis(p) {
  const a = p.analytics, box = $('#analysis');
  if (!a.valid && !a.net_per_spread) { box.innerHTML = `<div class="err-box">${a.reason}</div>`; return; }

  const warn = p.warnings.map(w => `<div class="warn-box">${w}</div>`).join('');
  const legs = p.legs.map(l => `<div class="leg-pill">
      <span class="tag ${l.side}">${l.side.toUpperCase()} ${l.ratio}×</span>
      <span class="sym">${l.symbol}</span>
      <span class="px">${fmt(l.price)} <span class="dim">(${fmt(l.bid)}/${fmt(l.ask)})</span></span>
    </div>`).join('');

  const g = a.greeks || {};
  const rows = [
    ['Net per spread', `${signed(a.net_per_spread)} ${a.direction}`, a.direction === 'credit' ? 'up' : ''],
    ['Total cash', money(a.net_cash), a.net_cash < 0 ? 'up' : ''],
  ];
  if (a.valid) rows.push(
    ['Max profit', a.profit_unbounded ? 'unlimited' : money(a.max_profit), 'up'],
    ['Max loss', a.loss_unbounded ? 'UNLIMITED' : money(a.max_loss), 'down'],
    ['Breakeven', (a.breakevens || []).map(b => fmt(b)).join(' · ') || '—', ''],
    ['Risk / reward', a.risk_reward ? '1 : ' + a.risk_reward : '—', ''],
    ['Capital at risk', a.capital_at_risk == null ? 'undefined' : money(a.capital_at_risk), ''],
  );
  rows.push(
    ['Net delta', signed(g.delta, 3), cls(g.delta)],
    ['Net gamma', signed(g.gamma, 4), ''],
    ['Net theta', signed(g.theta, 3), cls(g.theta)],
    ['Net vega', signed(g.vega, 3), ''],
  );

  box.innerHTML = warn + legs +
    (a.valid ? '' : `<div class="warn-box">${a.reason}</div>`) +
    `<div class="kv" style="margin-top:12px">` +
      rows.map(([k, v, c]) => `<span class="k">${k}</span><span class="v ${c}">${v}</span>`).join('') +
    `</div>` +
    `<div id="scorecard" style="margin-top:14px"></div>` +
    (a.payoff_curve ? `<div id="payoff" style="margin-top:14px"></div>` : '');

  if (a.payoff_curve) drawPayoff(a, p);
  if (S.score) renderScorecard(S.score);
}


// ------------------------------------------------------------ scorecard --
// Everything needed to judge a structure before sending it. Probabilities are
// model output (lognormal); they are labelled as such rather than presented as
// fact.
function renderScorecard(m) {
  const host = $('#scorecard');
  if (!host) return;
  const p = m.probability || {};
  const v = m.volatility || {};
  const l = m.liquidity || {};

  const cell = (k, val, sub, c) =>
    `<div class="sc"><div class="k">${k}</div><div class="v ${c || ''}">${val}</div>
     ${sub ? `<div class="s">${sub}</div>` : ''}</div>`;

  const tiles = [];
  if (p.model) {
    tiles.push(cell('POP', pct(p.pop), 'finish profitable', (p.pop ?? 0) >= 60 ? 'up' : ''));
    if (p.p50 != null) tiles.push(cell('P50', pct(p.p50), '≥50% max profit'));
    tiles.push(cell('Exp. value', signed(p.expected_value), 'model EV', cls(p.expected_value)));
    if (m.ev_pct_of_risk != null) tiles.push(cell('EV / risk', pct(m.ev_pct_of_risk), 'of capital'));
    if (p.prob_max_profit != null) tiles.push(cell('P(max win)', pct(p.prob_max_profit), '', 'up'));
    if (p.prob_max_loss != null) tiles.push(cell('P(max loss)', pct(p.prob_max_loss), '', 'down'));
    tiles.push(cell('Exp. move', '±' + fmt(p.expected_move_1sd), `1σ · ${pct(p.expected_move_pct, 1)}`));
  }
  if (m.return_on_capital_pct != null)
    tiles.push(cell('ROC', pct(m.return_on_capital_pct), m.annualised_roc_pct != null
      ? `${pct(m.annualised_roc_pct, 0)} annualised` : (m.annualised_roc_note || ''), 'up'));
  if (m.theta_yield_pct_per_day != null)
    tiles.push(cell('Theta yield', pct(m.theta_yield_pct_per_day, 3),
      `${signed(m.dollar_greeks?.theta_per_day)}/day`, cls(m.theta_yield_pct_per_day)));
  if (m.risk_pct_of_equity != null)
    tiles.push(cell('Risk', pct(m.risk_pct_of_equity, 2), 'of account equity',
      m.risk_pct_of_equity > 5 ? 'down' : ''));
  tiles.push(cell('Δ $', signed(m.dollar_greeks?.delta_dollars, 0), 'per 1% move',
    cls(m.dollar_greeks?.delta_dollars)));
  tiles.push(cell('Vega $', signed(m.dollar_greeks?.vega_per_1vol), 'per 1 IV pt'));
  tiles.push(cell('Liquidity', l.grade || '—',
    l.worst_spread_pct != null ? `${l.worst_spread_pct}% spread` : '',
    (l.score ?? 0) >= 60 ? 'up' : 'down'));
  if (v.iv != null) tiles.push(cell('IV', pct(v.iv), v.hv_20 != null ? `HV20 ${pct(v.hv_20)}` : ''));
  if (v.iv_hv_ratio != null)
    tiles.push(cell('IV / HV', fmt(v.iv_hv_ratio), v.iv_hv_ratio > 1.2 ? 'options rich'
      : v.iv_hv_ratio < 0.85 ? 'options cheap' : 'in line',
      v.iv_hv_ratio > 1.2 ? 'up' : ''));
  tiles.push(cell('DTE', m.dte, m.dte_far !== m.dte ? `far ${m.dte_far}` : ''));

  const be = (m.breakeven_detail || []).map(b =>
    `<div class="leg-pill"><span class="sym">BE ${fmt(b.price)}</span>
      <span class="px">${signed(b.distance_pct, 2)}% · ${b.sigma != null ? b.sigma + 'σ' : '—'}
      · touch ${pct(b.prob_touch_pct)}</span></div>`).join('');

  const verdict = (m.verdict?.positives || []).map(t => `<span class="vtag good">✓ ${t}</span>`).join('') +
    (m.verdict?.concerns || []).map(t => `<span class="vtag bad">✗ ${t}</span>`).join('');

  host.innerHTML =
    `<div class="sc-grid">${tiles.join('')}</div>` +
    (be ? `<div style="margin-top:10px">${be}</div>` : '') +
    (verdict ? `<div class="verdict">${verdict}</div>` : '') +
    (v.verdict ? `<p class="dim" style="margin:8px 0 0;font-size:11px">${v.verdict}</p>` : '') +
    (!p.model && p.note ? `<div class="warn-box" style="margin-top:8px">${p.note}</div>` : '') +
    `<p class="dim" style="margin:8px 0 0;font-size:10px">Probabilities are lognormal-model
      estimates at expiry from live IV — not forecasts. P50 is finishing at ≥50% of max profit,
      not touching it earlier.</p>`;
}

// ------------------------------------------------------- payoff diagram ---
// Single series, so no legend: the caption names it. Polarity is the encoding —
// green above the zero baseline, red below, neutral gray at zero.
function drawPayoff(a, p) {
  const host = $('#payoff');
  const pts = a.payoff_curve;
  if (!pts || pts.length < 2) return;

  const W = host.clientWidth || 420, H = 200;
  const M = { t: 14, r: 12, b: 26, l: 52 };
  const iw = W - M.l - M.r, ih = H - M.t - M.b;

  const xs = pts.map(d => d.s), ys = pts.map(d => d.pl);
  const x0 = Math.min(...xs), x1 = Math.max(...xs);
  let y0 = Math.min(...ys), y1 = Math.max(...ys);
  const pad = (y1 - y0) * 0.12 || 1; y0 -= pad; y1 += pad;
  const X = v => M.l + (v - x0) / (x1 - x0) * iw;
  const Y = v => M.t + (1 - (v - y0) / (y1 - y0)) * ih;
  const zeroY = Y(0);

  const line = pts.map((d, i) => `${i ? 'L' : 'M'}${X(d.s).toFixed(1)},${Y(d.pl).toFixed(1)}`).join('');
  const area = `M${X(pts[0].s).toFixed(1)},${zeroY.toFixed(1)}` +
    pts.map(d => `L${X(d.s).toFixed(1)},${Y(d.pl).toFixed(1)}`).join('') +
    `L${X(pts.at(-1).s).toFixed(1)},${zeroY.toFixed(1)}Z`;

  const ticks = 4, xt = [], yt = [];
  for (let i = 0; i <= ticks; i++) {
    xt.push(x0 + (x1 - x0) * i / ticks);
    yt.push(y0 + (y1 - y0) * i / ticks);
  }
  const spot = p.underlying.price;

  host.innerHTML = `
  <svg viewBox="0 0 ${W} ${H}" width="100%" height="${H}" style="overflow:visible" id="pfSvg">
    <defs>
      <clipPath id="above"><rect x="${M.l}" y="${M.t}" width="${iw}" height="${Math.max(0, zeroY - M.t)}"/></clipPath>
      <clipPath id="below"><rect x="${M.l}" y="${zeroY}" width="${iw}" height="${Math.max(0, M.t + ih - zeroY)}"/></clipPath>
    </defs>
    ${yt.map(v => `<line x1="${M.l}" x2="${M.l + iw}" y1="${Y(v).toFixed(1)}" y2="${Y(v).toFixed(1)}"
        stroke="var(--line)" stroke-width="1" opacity=".5"/>
      <text x="${M.l - 7}" y="${(Y(v) + 3.5).toFixed(1)}" text-anchor="end" font-size="9"
        fill="var(--faint)" class="mono">${v >= 0 ? '' : '-'}$${Math.round(Math.abs(v))}</text>`).join('')}
    <path d="${area}" fill="var(--up)" opacity=".18" clip-path="url(#above)"/>
    <path d="${area}" fill="var(--down)" opacity=".18" clip-path="url(#below)"/>
    <line x1="${M.l}" x2="${M.l + iw}" y1="${zeroY.toFixed(1)}" y2="${zeroY.toFixed(1)}"
      stroke="var(--dim)" stroke-width="1.5" stroke-dasharray="3 3"/>
    <path d="${line}" fill="none" stroke="var(--up)" stroke-width="2" clip-path="url(#above)"/>
    <path d="${line}" fill="none" stroke="var(--down)" stroke-width="2" clip-path="url(#below)"/>
    ${(a.breakevens || []).map(b => `<line x1="${X(b).toFixed(1)}" x2="${X(b).toFixed(1)}"
        y1="${M.t}" y2="${M.t + ih}" stroke="var(--warn)" stroke-width="1" stroke-dasharray="2 3" opacity=".8"/>
      <text x="${X(b).toFixed(1)}" y="${M.t - 4}" text-anchor="middle" font-size="9"
        fill="var(--warn)" class="mono">${fmt(b)}</text>`).join('')}
    <line x1="${X(spot).toFixed(1)}" x2="${X(spot).toFixed(1)}" y1="${M.t}" y2="${M.t + ih}"
      stroke="var(--accent)" stroke-width="1.5" opacity=".9"/>
    <circle cx="${X(spot).toFixed(1)}" cy="${M.t + ih}" r="3" fill="var(--accent)"/>
    ${xt.map(v => `<text x="${X(v).toFixed(1)}" y="${H - 8}" text-anchor="middle" font-size="9"
        fill="var(--faint)" class="mono">${fmt(v, 0)}</text>`).join('')}
    <g id="pfHover" style="display:none">
      <line id="pfLine" y1="${M.t}" y2="${M.t + ih}" stroke="var(--txt)" stroke-width="1" opacity=".5"/>
      <circle id="pfDot" r="4" fill="var(--panel)" stroke-width="2"/>
    </g>
    <rect x="${M.l}" y="${M.t}" width="${iw}" height="${ih}" fill="transparent" id="pfHit" style="cursor:crosshair"/>
  </svg>
  <div class="dim" style="font-size:11px;margin-top:5px;display:flex;gap:12px;flex-wrap:wrap">
    <span>P/L at expiration vs ${p.underlying.symbol} price</span>
    <span style="color:var(--accent)">▌spot ${fmt(spot)}</span>
    <span style="color:var(--warn)">▌breakeven</span>
    <span id="pfRead" class="mono"></span>
  </div>`;

  // crosshair + readout
  const svg = $('#pfSvg'), hit = $('#pfHit'), hov = $('#pfHover'), read = $('#pfRead');
  const at = sx => {
    let lo = 0, hi = pts.length - 1;
    while (hi - lo > 1) { const m = (lo + hi) >> 1; if (X(pts[m].s) < sx) lo = m; else hi = m; }
    return Math.abs(X(pts[lo].s) - sx) < Math.abs(X(pts[hi].s) - sx) ? pts[lo] : pts[hi];
  };
  const move = ev => {
    const r = svg.getBoundingClientRect();
    const sx = (ev.clientX - r.left) / r.width * W;
    const d = at(sx);
    hov.style.display = '';
    $('#pfLine').setAttribute('x1', X(d.s)); $('#pfLine').setAttribute('x2', X(d.s));
    const dot = $('#pfDot');
    dot.setAttribute('cx', X(d.s)); dot.setAttribute('cy', Y(d.pl));
    dot.setAttribute('stroke', d.pl >= 0 ? 'var(--up)' : 'var(--down)');
    read.innerHTML = `${fmt(d.s)} → <b class="${cls(d.pl)}">${money(d.pl, 0)}</b>`;
  };
  hit.addEventListener('mousemove', move);
  hit.addEventListener('mouseleave', () => { hov.style.display = 'none'; read.textContent = ''; });
}

// ------------------------------------------------------------------ send --
async function doSend() {
  if (!S.preview) return;
  const p = S.preview, a = p.analytics, qty = p.qty;
  const otype = $('#otypeSel').value;
  const lim = otype === 'limit' ? parseFloat($('#limitIn').value) : null;
  if (otype === 'limit' && !(lim > 0)) { toast('Enter a net limit price.', 'err'); return; }

  const legHtml = p.legs.map(l =>
    `<div class="leg-pill"><span class="tag ${l.side}">${l.side.toUpperCase()} ${l.ratio * qty}×</span>
     <span class="sym">${l.symbol}</span></div>`).join('');
  const risk = a.loss_unbounded
    ? '<div class="err-box"><b>UNLIMITED LOSS POTENTIAL.</b> This position has no capped downside.</div>'
    : `<div class="kv"><span class="k">Max loss</span><span class="v down">${money(a.max_loss)}</span>
       <span class="k">Max profit</span><span class="v up">${a.profit_unbounded ? 'unlimited' : money(a.max_profit)}</span></div>`;

  const marketClosed = S.gates && !(await api('/api/clock').catch(() => ({ is_open: true }))).is_open;
  const queueNote = marketClosed
    ? `<div class="warn-box">Market is closed — this will be sent as a <b>MARKET order</b>
        (${$('#intentSel').value.toUpperCase()}) and will execute at the next open,
        not at the limit shown above.</div>` : '';
  const ok = await confirmModal(
    `Send ${p.strategy.name}?`,
    `${queueNote}${risk}<p><b>${qty}×</b> ${p.strategy.name} on ${p.underlying.symbol} —
       ${otype} ${lim != null ? '@ net ' + fmt(lim) : ''} ${$('#tifSel').value.toUpperCase()}</p>
     ${legHtml}
     <p class="dim">Estimated cash: <b class="mono">${money(a.net_cash)}</b>
       (${a.direction})</p>`,
    'Send order', 'SEND');
  if (!ok) return;

  $('#sendBtn').disabled = true;
  try {
    const base = S.custom
      ? { legs: S.customLegs.map(l => ({ symbol: l.symbol, side: l.side, ratio: l.ratio })) }
      : { strategy: p.strategy.id, symbol: p.underlying.symbol,
          strikes: [...S.strikes].sort((x, y) => x - y),
          expirations: [...S.pickedExps].sort() };
    const res = await api('/api/order', { method: 'POST', body: {
      ...base, qty, order_type: otype, limit_price: lim,
      tif: $('#tifSel').value, intent: $('#intentSel').value, confirm: true,
    }});
    if (res.queued_for_next_open) {
      const side = (res.intent || 'open').toUpperCase();
      const when = res.next_open
        ? new Date(res.next_open).toLocaleString([], { weekday: 'short', hour: '2-digit', minute: '2-digit' })
        : 'the next session';
      await authorize('Market order queued',
        `<div class="ok-box"><b>MARKET ORDER PLACED — ${side}</b></div>
         <p>The market is closed, so this was queued as a <b>marketable limit</b>
            and will execute at the next open (${when}).</p>
         <div class="auth-row"><span class="s">${res.symbol || p.underlying.symbol}</span>
           <span>${fmt(res.qty, 0)} × ${p.strategy.name}</span></div>
         <p class="dim">Order ${res.id}<br>status ${res.status}</p>`,
        'OK');
      toast(`Market order queued for next open — ${side}`, 'ok', 9000);
    } else {
      toast(`Order ${res.status} — ${res.id.slice(0, 8)}`, 'ok', 7000);
    }
    S.preview = null;
    $('#analysis').innerHTML = `<div class="ok-box">Submitted: <b>${res.id}</b><br>status ${res.status}</div>`;
    loadAccount(); loadOrders();
  } catch (e) {
    const gated = /gate|risk rules/i.test(e.message);
    toast((gated ? 'Blocked: ' : 'Rejected: ') + e.message, 'err', 14000);
    if (gated) loadGates();
    $('#analysis').insertAdjacentHTML('afterbegin', `<div class="err-box">${e.message}</div>`);
  } finally { $('#sendBtn').disabled = false; }
}

// ------------------------------------------------------ authorize modal --
// One click arms the action; this dialog is the final authorization. No typing:
// the user asked for an approve/cancel mechanism, so the safety comes from
// showing exactly what will happen, not from a captcha.
function authorize(title, bodyHtml, execLabel = '⚡  EXECUTE') {
  return new Promise(resolve => {
    $('#aTitle').textContent = title;
    $('#aBody').innerHTML = bodyHtml;
    $('#aExec').innerHTML = execLabel;
    $('#authBg').classList.add('on');
    const done = v => {
      $('#authBg').classList.remove('on');
      $('#aExec').onclick = null; $('#aCancel').onclick = null;
      document.removeEventListener('keydown', esc);
      resolve(v);
    };
    const esc = e => { if (e.key === 'Escape') done(false); };
    document.addEventListener('keydown', esc);
    $('#aExec').onclick = () => done(true);
    $('#aCancel').onclick = () => done(false);
    $('#authBg').onclick = e => { if (e.target === $('#authBg')) done(false); };
  });
}

// ------------------------------------------------------------- positions --
S.positions = []; S.picked = new Set();

async function loadPositions() {
  const box = $('#posBox');
  try {
    S.positions = await api('/api/positions');
    $('#posCount').textContent = S.positions.length ? `(${S.positions.length})` : '';
    renderPositions();
  } catch (e) { box.innerHTML = `<div class="err-box">${e.message}</div>`; }
}

function positionRows() {
  let rows = [...S.positions];
  const f = $('#posFilter').value;
  if (f === 'options') rows = rows.filter(r => r.is_option);
  if (f === 'equity') rows = rows.filter(r => !r.is_option);
  if (f === 'winners') rows = rows.filter(r => (r.unrealized_pl ?? 0) > 0);
  if (f === 'losers') rows = rows.filter(r => (r.unrealized_pl ?? 0) < 0);
  const sort = $('#posSort').value;
  const key = { symbol: r => r.symbol, pl: r => -(r.unrealized_pl ?? 0),
                value: r => -Math.abs(r.market_value ?? 0),
                dte: r => r.dte ?? 9999 }[sort];
  return rows.sort((a, b) => { const x = key(a), y = key(b);
    return typeof x === 'string' ? x.localeCompare(y) : x - y; });
}

function renderPositions() {
  const box = $('#posBox'), rows = positionRows();
  const tot = S.positions.reduce((a, r) => a + (r.unrealized_pl ?? 0), 0);
  const val = S.positions.reduce((a, r) => a + (r.market_value ?? 0), 0);
  $('#posTotals').innerHTML =
    `${S.positions.length} positions &nbsp; value <b>${money(val)}</b> &nbsp; ` +
    `P/L <b class="${cls(tot)}">${signed(tot)}</b>`;
  $('#flattenBtn').disabled = !S.positions.length;

  if (!rows.length) { box.innerHTML = '<div class="empty">Nothing matches that filter.</div>'; return; }

  const maxAbs = Math.max(...rows.map(r => Math.abs(r.unrealized_pl ?? 0)), 1);
  const head = `<tr><th class="pick"></th><th>Symbol</th><th>Qty</th><th>Avg</th><th>Last</th>
    <th>Value</th><th>P/L</th><th>%</th><th></th><th>DTE</th><th></th></tr>`;
  const row = r => {
    const pl = r.unrealized_pl ?? 0;
    const w = Math.abs(pl) / maxAbs * 100;
    return `<tr class="${S.picked.has(r.symbol) ? 'sel-row' : ''}" data-sym="${r.symbol}">
      <td class="pick"><input type="checkbox" data-pick="${r.symbol}" ${S.picked.has(r.symbol) ? 'checked' : ''}></td>
      <td>${r.symbol}${r.is_option ? `<br><span class="dim" style="font-size:10px">${r.underlying} ${r.strike} ${r.option_type} · ${r.expiration}</span>` : ''}</td>
      <td class="${cls(r.qty)}">${fmt(r.qty, 0)}</td>
      <td>${fmt(r.avg_entry_price)}</td><td>${fmt(r.current_price)}</td>
      <td>${money(r.market_value)}</td>
      <td class="${cls(pl)}">${signed(pl)}</td>
      <td class="${cls(r.unrealized_plpc)}">${r.unrealized_plpc == null ? '—' : signed(r.unrealized_plpc * 100, 1) + '%'}</td>
      <td><div class="bar"><i style="width:${w}%;background:var(--${pl >= 0 ? 'up' : 'down'})"></i></div></td>
      <td class="${r.dte != null && r.dte <= 2 ? 'down' : ''}">${r.dte ?? '—'}</td>
      <td><button class="btn sm danger" data-close="${r.symbol}">Close</button></td>
    </tr>`;
  };

  const group = $('#posGroup').value;
  let html = '';
  if (group === 'none') {
    html = `<table><thead>${head}</thead><tbody>${rows.map(row).join('')}</tbody></table>`;
  } else {
    const keyOf = r => group === 'underlying' ? r.underlying : (r.expiration || 'equity');
    const groups = {};
    rows.forEach(r => (groups[keyOf(r)] ||= []).push(r));
    html = Object.entries(groups).sort().map(([g, rs]) => {
      const gp = rs.reduce((a, r) => a + (r.unrealized_pl ?? 0), 0);
      const gv = rs.reduce((a, r) => a + (r.market_value ?? 0), 0);
      return `<div class="grp-head"><span>${g}</span><span class="dim">${rs.length} leg${rs.length > 1 ? 's' : ''}</span>
        <span class="r">value ${money(gv)} &nbsp; P/L <b class="${cls(gp)}">${signed(gp)}</b></span></div>
        <table><thead>${head}</thead><tbody>${rs.map(row).join('')}</tbody></table>`;
    }).join('');
  }
  box.innerHTML = html;

  $$('[data-close]', box).forEach(b => b.onclick = e => { e.stopPropagation(); closeOne(b.dataset.close); });
  $$('[data-pick]', box).forEach(c => c.onchange = () => {
    c.checked ? S.picked.add(c.dataset.pick) : S.picked.delete(c.dataset.pick);
    $('#closeSelected').disabled = !S.picked.size;
    $('#closeSelected').textContent = S.picked.size ? `Close selected (${S.picked.size})` : 'Close selected';
    renderPositions();
  });
  $$('tr[data-sym]', box).forEach(tr => tr.onclick = e => {
    if (e.target.closest('button, input')) return;
    const c = $(`[data-pick="${CSS.escape(tr.dataset.sym)}"]`, box);
    if (c) { c.checked = !c.checked; c.onchange(); }
  });
  $('#closeSelected').disabled = !S.picked.size;
}

function posLine(p) {
  return `<div class="auth-row"><span class="s">${p.symbol}</span>
    <span>${fmt(p.qty, 0)} @ ${fmt(p.current_price)}</span>
    <span class="${cls(p.unrealized_pl)}">${signed(p.unrealized_pl)}</span></div>`;
}

async function closeOne(symbol) {
  const p = S.positions.find(x => x.symbol === symbol) || { symbol };
  const ok = await authorize('Close position',
    `<p>Submit a market order to close this position.</p>${posLine(p)}
     <p class="dim">Closing is permitted even while the trading gates are shut.</p>`,
    '⚡  CLOSE POSITION');
  if (!ok) return;
  try {
    const r = await api(`/api/positions/${encodeURIComponent(symbol)}/close`,
                        { method: 'POST', body: { confirm: true } });
    if (r.queued_for_next_open) {
      const when = r.next_open
        ? new Date(r.next_open).toLocaleString([], { weekday: 'short', hour: '2-digit', minute: '2-digit' })
        : 'the next open';
      await authorize('Market order queued',
        `<div class="ok-box"><b>MARKET ORDER PLACED — CLOSE</b></div>
         <p>The market is closed, so this close was queued as a <b>marketable
            limit</b> and will execute at the next open (${when}).</p>
         <div class="auth-row"><span class="s">${symbol}</span><span>${r.status}</span></div>`,
        'OK');
      toast(`Close queued for next open — ${symbol}`, 'ok', 9000);
    } else {
      toast(`Closing ${symbol} — ${r.status}`, 'ok');
    }
    S.picked.delete(symbol);
    loadPositions(); loadAccount();
  } catch (e) { toast(e.message, 'err', 9000); }
}

async function closeSelected() {
  const picks = S.positions.filter(p => S.picked.has(p.symbol));
  if (!picks.length) return;
  const pl = picks.reduce((a, p) => a + (p.unrealized_pl ?? 0), 0);
  const ok = await authorize(`Close ${picks.length} position${picks.length > 1 ? 's' : ''}`,
    `<p>Market orders will be submitted for each of these:</p>
     <div class="auth-list">${picks.map(posLine).join('')}</div>
     <div class="auth-total"><span>Realizing</span><span class="${cls(pl)}">${signed(pl)}</span></div>`,
    `⚡  CLOSE ${picks.length}`);
  if (!ok) return;
  let done = 0;
  for (const p of picks) {
    try { await api(`/api/positions/${encodeURIComponent(p.symbol)}/close`,
                    { method: 'POST', body: { confirm: true } }); done++; }
    catch (e) { toast(`${p.symbol}: ${e.message}`, 'err', 9000); }
  }
  toast(`Closed ${done}/${picks.length}`, done === picks.length ? 'ok' : 'err');
  S.picked.clear(); loadPositions(); loadAccount();
}

// Single click -> final authorization -> execute. Nothing is sent until EXECUTE.
async function doFlatten() {
  let pos = S.positions;
  try { pos = await api('/api/positions'); S.positions = pos; } catch {}
  if (!pos.length) { toast('No open positions.', 'info'); return; }
  const pl = pos.reduce((a, p) => a + (p.unrealized_pl ?? 0), 0);
  const val = pos.reduce((a, p) => a + (p.market_value ?? 0), 0);
  const ok = await authorize('FLATTEN ENTIRE PORTFOLIO',
    `<div class="err-box"><b>This closes every open position and cancels every working order.</b>
      Market orders are used, so fills happen at whatever the book offers.</div>
     <div class="auth-list">${pos.map(posLine).join('')}</div>
     <div class="auth-total"><span>${pos.length} positions · value ${money(val)}</span>
       <span>Realizing <b class="${cls(pl)}">${signed(pl)}</b></span></div>`,
    '⚡  FLATTEN ALL');
  if (!ok) { toast('Flatten cancelled — nothing was sent.', 'info'); return; }
  try {
    const r = await api('/api/flatten', { method: 'POST', body: { confirm: true } });
    toast(`Flatten submitted for ${r.closed.length} position(s)`, 'ok', 8000);
    S.picked.clear(); loadPositions(); loadOrders(); loadAccount();
  } catch (e) { toast(e.message, 'err', 12000); }
}


// -------------------------------------------------------------- analytics --
const pct = (v, d = 1) => v == null ? '—' : Number(v).toFixed(d) + '%';

function kpi(k, v, sub, c) {
  return `<div class="kpi"><div class="k">${k}</div>
    <div class="v ${c || ''}">${v}</div>${sub ? `<div class="s">${sub}</div>` : ''}</div>`;
}

async function loadAnalytics() {
  const box = $('#kpiBox');
  box.innerHTML = '<div class="empty"><span class="spin"></span> crunching…</div>';
  try {
    const p = await api(`/api/portfolio?period=${$('#anPeriod').value}`);
    S.portfolio = p;
    renderKPIs(p); renderCurve(p.curve); renderPGreeks(p.greeks);
    renderConcentration(p.concentration); renderTrades(p.recent_trades, p.closed);
  } catch (e) { box.innerHTML = `<div class="err-box">${e.message}</div>`; }
}

function renderKPIs(p) {
  const a = p.account, o = p.open, c = p.closed, cv = p.curve, cb = p.combined;
  const tiles = [
    kpi('Equity', money(a.equity, 2), `day ${signed(a.day_pl)} (${pct(a.day_pl_pct, 2)})`, cls(a.day_pl)),
    kpi('Total P/L', signed(cb.total_pl), 'realised + open', cls(cb.total_pl)),
    kpi('Realised', signed(cb.realised_pl), `${c.count || 0} closed trades`, cls(cb.realised_pl)),
    kpi('Unrealised', signed(cb.unrealised_pl), `${o.positions} open`, cls(cb.unrealised_pl)),
    kpi('Win rate', pct(c.win_rate_pct), `${c.wins || 0}W / ${c.losses || 0}L`,
        (c.win_rate_pct ?? 0) >= 50 ? 'up' : 'down'),
    kpi('Profit factor', c.profit_factor ?? '—', 'gross win ÷ gross loss',
        (c.profit_factor ?? 0) >= 1 ? 'up' : 'down'),
    kpi('Expectancy', signed(c.expectancy), 'per trade', cls(c.expectancy)),
    kpi('Payoff ratio', c.payoff_ratio ?? '—', 'avg win ÷ avg loss'),
    kpi('Best win', signed(c.best_win?.pl), c.best_win?.symbol || '—', 'up'),
    kpi('Worst loss', signed(c.worst_loss?.pl), c.worst_loss?.symbol || '—', 'down'),
    kpi('Avg win', signed(c.avg_win), `avg loss ${signed(c.avg_loss)}`, 'up'),
    kpi('Max drawdown', signed(cv.max_drawdown), pct(cv.max_drawdown_pct, 2), 'down'),
    kpi('Current DD', signed(cv.current_drawdown), pct(cv.current_drawdown_pct, 2),
        cls(cv.current_drawdown)),
    kpi('Realised DD', signed(c.max_realised_drawdown), 'closed-trade curve', 'down'),
    kpi('Sharpe', cv.sharpe ?? '—', `sortino ${cv.sortino ?? '—'}`,
        (cv.sharpe ?? 0) >= 0 ? 'up' : 'down'),
    kpi('Ann. vol', pct(cv.annualised_vol_pct, 2), `daily ${pct(cv.daily_vol_pct, 3)}`),
    kpi('Gross exposure', money(o.gross_exposure, 0), pct(o.gross_pct_of_equity, 1)),
    kpi('Avg hold', c.avg_hold_days != null ? c.avg_hold_days + 'd' : '—',
        `${c.options_trades || 0} opt / ${c.equity_trades || 0} eq`),
    kpi('Expiring ≤7d', o.expiring_within_7d, `${o.option_legs} option legs`,
        o.expiring_within_7d ? 'down' : ''),
    kpi('Open W/L', `${o.winners}/${o.losers}`, 'winners / losers'),
  ];
  $('#kpiBox').innerHTML = `<div class="kpis">${tiles.join('')}</div>`;
}

// Equity curve: one series, one axis. Drawdown is shown as the shaded gap
// beneath the running peak rather than as a second y-scale.
function renderCurve(cv) {
  const host = $('#curveBox');
  if (!cv || !cv.points || cv.points.length < 2) {
    host.innerHTML = `<div class="empty">${cv?.error || 'not enough history'}</div>`;
    return;
  }
  const pts = cv.points;
  const W = host.clientWidth || 900, H = 240;
  const M = { t: 14, r: 14, b: 26, l: 66 };
  const iw = W - M.l - M.r, ih = H - M.t - M.b;
  const eq = pts.map(p => p.equity);
  let y0 = Math.min(...eq), y1 = Math.max(...eq);
  const pad = (y1 - y0) * 0.15 || 1; y0 -= pad; y1 += pad;
  const X = i => M.l + (i / (pts.length - 1)) * iw;
  const Y = v => M.t + (1 - (v - y0) / (y1 - y0)) * ih;

  let peak = -Infinity;
  const peaks = pts.map(p => (peak = Math.max(peak, p.equity)));
  const line = pts.map((p, i) => `${i ? 'L' : 'M'}${X(i).toFixed(1)},${Y(p.equity).toFixed(1)}`).join('');
  const ddArea = peaks.map((v, i) => `${i ? 'L' : 'M'}${X(i).toFixed(1)},${Y(v).toFixed(1)}`).join('') +
    pts.slice().reverse().map((p, j) => `L${X(pts.length - 1 - j).toFixed(1)},${Y(p.equity).toFixed(1)}`).join('') + 'Z';
  const base = cv.base_value;
  const ticks = [y0, (y0 + y1) / 2, y1].concat(base >= y0 && base <= y1 ? [base] : []);

  host.innerHTML = `
  <svg viewBox="0 0 ${W} ${H}" width="100%" height="${H}" id="eqSvg" style="overflow:visible">
    ${ticks.map(v => `<line x1="${M.l}" x2="${M.l + iw}" y1="${Y(v).toFixed(1)}" y2="${Y(v).toFixed(1)}"
       stroke="${Math.abs(v - base) < 1e-9 ? 'var(--dim)' : 'var(--line)'}" stroke-width="1"
       stroke-dasharray="${Math.abs(v - base) < 1e-9 ? '3 3' : ''}" opacity=".6"/>
      <text x="${M.l - 8}" y="${(Y(v) + 3.5).toFixed(1)}" text-anchor="end" font-size="9"
       fill="var(--faint)" class="mono">$${Math.round(v).toLocaleString()}</text>`).join('')}
    <path d="${ddArea}" fill="var(--down)" opacity=".13"/>
    <path d="${line}" fill="none" stroke="var(--accent)" stroke-width="2"/>
    <g id="eqHover" style="display:none">
      <line id="eqLine" y1="${M.t}" y2="${M.t + ih}" stroke="var(--txt)" stroke-width="1" opacity=".5"/>
      <circle id="eqDot" r="4" fill="var(--panel)" stroke="var(--accent)" stroke-width="2"/>
    </g>
    <rect x="${M.l}" y="${M.t}" width="${iw}" height="${ih}" fill="transparent"
          id="eqHit" style="cursor:crosshair"/>
  </svg>
  <div class="dim" style="font-size:11px;margin-top:6px;display:flex;gap:16px;flex-wrap:wrap">
    <span style="color:var(--accent)">▬ equity</span>
    <span style="color:var(--down)">▨ drawdown from peak</span>
    <span>start ${money(cv.base_value, 0)} → ${money(cv.end_equity, 0)}</span>
    <span class="${cls(cv.total_pl)}">${signed(cv.total_pl)} (${pct(cv.total_return_pct, 2)})</span>
    <span id="eqRead" class="mono"></span>
  </div>`;

  const svg = $('#eqSvg'), hit = $('#eqHit'), hov = $('#eqHover'), read = $('#eqRead');
  hit.addEventListener('mousemove', ev => {
    const r = svg.getBoundingClientRect();
    const i = Math.max(0, Math.min(pts.length - 1,
      Math.round(((ev.clientX - r.left) / r.width * W - M.l) / iw * (pts.length - 1))));
    const p = pts[i];
    hov.style.display = '';
    $('#eqLine').setAttribute('x1', X(i)); $('#eqLine').setAttribute('x2', X(i));
    $('#eqDot').setAttribute('cx', X(i)); $('#eqDot').setAttribute('cy', Y(p.equity));
    const d = new Date(p.t * 1000).toLocaleDateString();
    read.innerHTML = `${d} &nbsp; <b>${money(p.equity, 0)}</b> &nbsp;
      <span class="${cls(p.drawdown)}">${signed(p.drawdown)} (${pct(p.drawdown_pct, 2)})</span>`;
  });
  hit.addEventListener('mouseleave', () => { hov.style.display = 'none'; read.textContent = ''; });
}

function renderPGreeks(g) {
  const box = $('#pgreeksBox');
  if (!g || g.error) { box.innerHTML = `<div class="err-box">${g?.error || 'unavailable'}</div>`; return; }
  const d = g.dollar_greeks, n = g.net_greeks;
  box.innerHTML = `<div class="sc-grid">
      <div class="sc"><div class="k">Delta (shares)</div><div class="v ${cls(d.delta_shares)}">${fmt(d.delta_shares, 1)}</div>
        <div class="s">directional exposure</div></div>
      <div class="sc"><div class="k">Theta / day</div><div class="v ${cls(d.theta_per_day)}">${signed(d.theta_per_day)}</div>
        <div class="s">time decay $/day</div></div>
      <div class="sc"><div class="k">Vega / 1 vol pt</div><div class="v">${signed(d.vega_per_1vol)}</div>
        <div class="s">per 1 IV point</div></div>
      <div class="sc"><div class="k">Gamma / 1 pt</div><div class="v">${fmt(d.gamma_per_1pt, 3)}</div>
        <div class="s">Δ change per $1</div></div>
      <div class="sc"><div class="k">Net delta</div><div class="v">${fmt(n.delta, 3)}</div><div class="s">contracts</div></div>
      <div class="sc"><div class="k">Equity delta</div><div class="v">${fmt(g.equity_delta_shares, 0)}</div>
        <div class="s">shares held</div></div>
    </div>` +
    (g.no_quote?.length ? `<div class="warn-box" style="margin-top:10px">No live quote for
      ${g.no_quote.join(', ')} — excluded from the greeks above.</div>` : '');
}

function renderConcentration(rows) {
  const box = $('#concBox');
  if (!rows?.length) { box.innerHTML = '<div class="empty">No open exposure.</div>'; return; }
  box.innerHTML = `<table><thead><tr><th>Underlying</th><th>Legs</th><th>Value</th>
      <th>Unrealised</th><th>Share</th><th></th></tr></thead><tbody>` +
    rows.map(r => `<tr><td>${r.underlying}</td><td>${r.legs}</td>
      <td>${money(r.market_value)}</td>
      <td class="${cls(r.unrealized_pl)}">${signed(r.unrealized_pl)}</td>
      <td>${pct(r.concentration_pct)}</td>
      <td><div class="meter"><i style="width:${r.concentration_pct}%"></i></div></td></tr>`).join('') +
    '</tbody></table>';
}

function renderTrades(trades, stats) {
  const box = $('#tradesBox');
  $('#tradeCount').textContent = stats?.count ? `(${stats.count})` : '';
  if (!trades?.length) {
    box.innerHTML = `<div class="empty">${stats?.note || stats?.error || 'No closed round trips yet.'}</div>`;
    return;
  }
  box.innerHTML = `<table><thead><tr><th>Closed</th><th>Symbol</th><th>Dir</th><th>Qty</th>
      <th>Entry</th><th>Exit</th><th>P/L</th><th>%</th><th>Held</th></tr></thead><tbody>` +
    trades.map(t => `<tr>
      <td>${new Date(t.closed_at).toLocaleString([], { month: 'short', day: 'numeric', hour: '2-digit', minute: '2-digit' })}</td>
      <td>${t.symbol}</td><td>${t.direction}</td><td>${fmt(t.qty, 0)}</td>
      <td>${fmt(t.entry)}</td><td>${fmt(t.exit)}</td>
      <td class="${cls(t.pl)}">${signed(t.pl)}</td>
      <td class="${cls(t.pl_pct)}">${t.pl_pct == null ? '—' : signed(t.pl_pct, 1) + '%'}</td>
      <td>${t.held_days == null ? '—' : t.held_days + 'd'}</td></tr>`).join('') +
    '</tbody></table>';
}

// ---------------------------------------------------------------- safety --
async function loadGates() {
  try {
    const g = await api('/api/gates');
    S.gates = g;
    const b = $('#gateBadge');
    const live = g.live, paper = g.paper_ok;
    b.textContent = live ? 'LIVE ARMED' : paper ? 'paper open' : 'gates shut';
    b.className = 'badge ' + (live ? 'armed' : paper ? 'open' : 'closed');
    $('#safetyDot').textContent = live ? '●' : '';
    $('#safetyDot').className = live ? 'down' : 'dim';
    if ($('#view-safety').classList.contains('on')) renderSafety(g);
    return g;
  } catch (e) { $('#gateBadge').textContent = 'gates ?'; }
}

function gateRow(key, label, sub, g, isLive) {
  const on = g.on;
  const left = g.seconds_left;
  const ttl = left != null && on
    ? `<span class="ttl">auto-disarms in ${Math.floor(left / 60)}m ${left % 60}s</span>` : '';
  return `<div class="gate ${isLive ? 'live' : ''} ${on ? 'on' : ''}">
      <div class="switch ${isLive ? 'live' : ''} ${on ? 'on' : ''}" data-gate="${key}"></div>
      <div class="info"><div class="nm">${label}</div>
        <div class="sub">${sub} — currently <b>${g.why}</b></div>${ttl}</div>
      ${on ? `<button class="btn sm" data-renew="${key}">Renew</button>` : ''}
    </div>`;
}

function renderSafety(g) {
  $('#gatePanel').innerHTML =
    gateRow('paper', 'Paper trading', 'Allows orders on the paper account', g.paper, false) +
    `<div class="gate-chain">LIVE requires <b>BOTH</b> switches below. Turning either off
       kills live instantly and drops the broker session.</div>` +
    gateRow('live_a', 'LIVE gate 1 — ARM', 'First of two sequential gates', g.live_a, true) +
    gateRow('live_b', 'LIVE gate 2 — ENABLE', 'Second gate; both must be on', g.live_b, true) +
    `<div class="${g.live ? 'err-box' : 'ok-box'}" style="margin-top:12px">
       ${g.live ? '<b>LIVE TRADING IS ARMED.</b> Real money can move.'
                : 'Live trading is blocked.'} Account mode: <b>${g.mode.toUpperCase()}</b>.</div>
     <div class="warn-box">Closing positions is always allowed, even with every gate shut —
       a kill switch that traps you in a position is not a safety feature.</div>`;

  $$('#gatePanel [data-gate]').forEach(sw => sw.onclick = () => toggleGate(sw.dataset.gate));
  $$('#gatePanel [data-renew]').forEach(b => b.onclick = async () => {
    try { await api('/api/gates/renew', { method: 'POST', body: { gate: b.dataset.renew } });
      toast('Renewed', 'ok'); loadGates(); } catch (e) { toast(e.message, 'err'); }
  });

  const k = g.killswitch;
  $('#ksPanel').innerHTML = `
    <div class="kv">
      <span class="k">Deadman timer</span><span class="v ${k.deadman.running ? 'up' : 'down'}">
        ${k.deadman.running ? 'running' : 'stopped'} · ${k.deadman.poll_seconds}s</span>
      <span class="k">ntfy listener</span><span class="v ${k.ntfy.enabled ? (k.ntfy.connected ? 'up' : 'down') : 'dim'}">
        ${!k.ntfy.enabled ? 'disabled' : k.ntfy.connected ? 'connected' : 'reconnecting'}</span>
      <span class="k">ntfy topic</span><span class="v">${k.ntfy.topic || '—'}</span>
      <span class="k">Webhook</span><span class="v ${k.webhook.token_set ? 'up' : 'down'}">
        ${k.webhook.token_set ? 'token set' : 'no token'}</span>
    </div>
    <p class="dim" style="margin:12px 0 4px">Kill from anywhere — all four are independent:</p>
    <div class="auth-row"><span class="s">This page</span><span>the red KILL button</span></div>
    <div class="auth-row"><span class="s">CLI</span><span>trade.ai gate kill</span></div>
    <div class="auth-row"><span class="s">Phone / anywhere</span><span>ntfy: send "kill"</span></div>
    <div class="auth-row"><span class="s">Any HTTP client</span><span>GET /api/kill/&lt;token&gt;</span></div>
    <p class="dim" style="margin-top:10px">Run <span class="mono">trade.ai killswitch setup</span>
      for the phone instructions and your token.</p>`;

  api('/api/gates/audit?limit=40').then(a => {
    $('#auditBox').innerHTML = !a.length ? '<div class="empty">No gate activity yet.</div>'
      : `<table><thead><tr><th>When</th><th>Action</th><th>Source</th><th>Detail</th></tr></thead><tbody>` +
        a.map(x => `<tr><td>${new Date(x.at * 1000).toLocaleString()}</td>
          <td class="${x.action === 'KILL' ? 'down' : ''}">${x.action}</td>
          <td>${x.source}</td><td>${x.detail || ''}</td></tr>`).join('') + '</tbody></table>';
  }).catch(() => {});
}

async function toggleGate(key) {
  const g = S.gates?.[key];
  if (!g) return;
  if (g.on) {
    try { await api('/api/gates/close', { method: 'POST', body: { gate: key } });
      toast(`${key} closed`, 'ok'); loadGates(); } catch (e) { toast(e.message, 'err'); }
    return;
  }
  const isLive = key.startsWith('live');
  if (isLive) {
    const other = key === 'live_a' ? 'live_b' : 'live_a';
    const otherOn = S.gates[other]?.on;
    const ok = await authorize(`Arm ${key === 'live_a' ? 'LIVE gate 1 (ARM)' : 'LIVE gate 2 (ENABLE)'}`,
      `<div class="err-box">This is a <b>live money</b> gate.</div>
       <p>${otherOn
          ? '<b class="down">The other live gate is already on — arming this one enables LIVE TRADING immediately.</b>'
          : 'The other live gate is still off, so live trading stays blocked until you arm that one too.'}</p>
       <p class="dim">This arm auto-disarms after 30 minutes unless renewed.</p>`,
      '⚡  ARM');
    if (!ok) return;
  }
  try { await api('/api/gates/open', { method: 'POST', body: { gate: key } });
    toast(`${key} opened`, 'ok'); loadGates(); } catch (e) { toast(e.message, 'err', 9000); }
}

async function doKill() {
  const ok = await authorize('KILL LIVE TRADING',
    `<div class="err-box"><b>This shuts both live gates and cancels every working order.</b></div>
     <p>Open positions are <b>not</b> closed — use Flatten for that.</p>
     <p class="dim">Re-arming requires both live switches again, deliberately.</p>`,
    '⚡  KILL NOW');
  if (!ok) return;
  try {
    const r = await api('/api/kill', { method: 'POST', body: { reason: 'GUI kill button', source: 'gui' } });
    toast(`Killed. ${r.cancelled_orders ?? 0} order(s) cancelled.`, 'ok', 8000);
    loadGates(); loadOrders();
  } catch (e) { toast(e.message, 'err', 9000); }
}

// --------------------------------------------------------------- plugins --
let screenRevision = 0;
let pluginRevision = 0;

function clearScreen() {
  ++screenRevision;
  $('#screenResults').replaceChildren();
  $('#scanBtn').disabled = false;
}

function showScreen(result) {
  const box = $('#screenResults');
  const demo = result.source === 'demo';
  const metric = result.metric === 'unique_authors' ? 'distinct authors' : 'mentions';
  const status = result.spike == null ? 'No baseline' : result.spike ? 'Attention spike' : 'No spike';
  const origin = demo ? 'DEMO · synthetic' : result.source === 'assetfeed' ? 'AssetFeed' : 'Local import';
  const title = el('strong', demo ? 'demo-label' : '', origin + ' · ' + result.symbol);
  const mood = result.mood == null ? 'unavailable' : result.mood + '/100';
  const ratio = result.ratio == null ? '—' : fmt(result.ratio, 2) + '×';
  box.replaceChildren(title, el('span', 'pill', status),
    el('span', 'mono', result.count + ' ' + metric + ' · ' + ratio),
    el('span', 'dim', '5-day median ' + result.baseline),
    el('span', '', 'Mood ' + mood),
    el('span', 'dim', result.as_of + ' UTC'));
}

async function scanLocal() {
  clearScreen();
  const revision = screenRevision;
  const symbol = S.symbol;
  if ($('#symIn').value.trim().toUpperCase() !== symbol) {
    $('#screenResults').textContent = 'Select the ticker or press Enter before scanning.';
    return;
  }
  const name = $('#scanSelect').value;
  const box = $('#screenResults');
  $('#scanBtn').disabled = true;
  box.textContent = 'Reading local snapshot…';
  try {
    const result = await api('/api/scanners/' + encodeURIComponent(name) + '/run',
      {method: 'POST', body: {symbol}});
    if (revision !== screenRevision || symbol !== S.symbol) return;
    if (result.symbol !== symbol) throw new Error('Ticker mismatch');
    showScreen(result);
  } catch (e) {
    if (revision === screenRevision) box.textContent = symbol + ' · ' + e.message;
  } finally {
    if (revision === screenRevision) $('#scanBtn').disabled = false;
  }
}

function setScreens(data) {
  clearScreen();
  const select = $('#scanSelect');
  select.replaceChildren();
  for (const item of data.scanners) {
    if (!item.runnable || !data.panels.some(p => p.type === 'attention-v1' &&
        p.scanner === item.name && p.plugin === item.plugin)) continue;
    select.add(new Option(item.name.replaceAll('-', ' '), item.name));
  }
  $('#chainScreens').hidden = !select.options.length;
  select.onchange = clearScreen;
  $('#scanBtn').onclick = scanLocal;
}

async function loadPlugins() {
  const revision = ++pluginRevision;
  const box = $('#plugBox');
  try {
    const d = await api('/api/plugins');
    if (revision !== pluginRevision) return;
    setScreens(d);
    $('#plugCount').textContent = d.plugins.length ? '(' + d.plugins.length + ')' : '';
    box.replaceChildren();
    if (!d.plugins.length) box.append(el('div', 'empty', 'No plugins installed.'));
    for (const p of d.plugins) {
      const card = el('div', 'plug');
      const title = el('h4', '', p.name);
      title.append(el('span', 'pill', 'v' + p.version));
      if (!p.enabled) title.append(el('span', 'pill', 'disabled'));
      if (p.data_only && !p.error) {
        const toggle = el('button', 'btn sm', p.enabled ? 'Disable scanner' : 'Enable scanner');
        toggle.onclick = async () => {
          toggle.disabled = true;
          try {
            await api('/api/plugins/' + encodeURIComponent(p.name) + '/enabled',
              {method: 'POST', body: {enabled: !p.enabled}});
            await loadPlugins();
          } catch (e) { toast(e.message, 'err'); toggle.disabled = false; }
        };
        title.append(toggle);
      }
      card.append(title, el('div', 'dim', p.description));
      if (p.error) card.append(el('div', 'err-box', p.error));
      const provides = el('div', 'prov');
      for (const [key, values] of Object.entries(p.provides || {})) {
        for (const v of values) provides.append(el('span', 'pill', key.replaceAll('_', ' ') + ': ' + v));
      }
      card.append(provides, el('small', 'dim mono', p.path));
      box.append(card);
    }
  } catch (e) {
    if (revision !== pluginRevision) return;
    setScreens({scanners: []});
    box.replaceChildren(el('div', 'err-box', e.message));
  }
}

// ---------------------------------------------------------------- orders --
async function loadOrders() {
  const box = $('#ordBox');
  try {
    const rows = await api(`/api/orders?status=${$('#ordStatus').value}&limit=60`);
    const open = rows.filter(r => r.cancelable).length;
    $('#ordCount').textContent = open ? `(${open})` : '';
    if (!rows.length) { box.innerHTML = '<div class="empty">No orders.</div>'; return; }
    box.innerHTML = `<table><thead><tr>
      <th>Submitted</th><th>Symbol</th><th>Class</th><th>Side</th><th>Type</th>
      <th>Qty</th><th>Filled</th><th>Limit</th><th>Avg fill</th><th>Status</th><th></th>
      </tr></thead><tbody>` +
      rows.map(r => `<tr>
        <td>${r.submitted_at ? new Date(r.submitted_at).toLocaleString([], { month: 'short', day: 'numeric', hour: '2-digit', minute: '2-digit' }) : '—'}</td>
        <td>${r.symbol}${r.legs.length ? `<br><span class="dim" style="font-size:10px">${r.legs.map(l => `${l.side} ${fmt(l.ratio_qty, 0)}× ${l.symbol}`).join('<br>')}</span>` : ''}</td>
        <td>${r.order_class}</td><td>${r.side ?? '—'}</td><td>${r.type ?? '—'}</td>
        <td>${fmt(r.qty, 0)}</td><td>${fmt(r.filled_qty, 0)}</td>
        <td>${fmt(r.limit_price)}</td><td>${fmt(r.filled_avg_price)}</td>
        <td class="${r.status === 'filled' ? 'up' : r.status.includes('reject') || r.status.includes('cancel') ? 'dim' : ''}">${r.status}</td>
        <td>${r.cancelable ? `<button class="btn sm" data-cancel="${r.id}">Cancel</button>` : ''}</td>
      </tr>`).join('') + '</tbody></table>';
    $$('[data-cancel]', box).forEach(b => b.onclick = async () => {
      try { await api('/api/order/' + b.dataset.cancel, { method: 'DELETE' });
        toast('Cancelled', 'ok'); loadOrders(); }
      catch (e) { toast(e.message, 'err'); }
    });
  } catch (e) { box.innerHTML = `<div class="err-box">${e.message}</div>`; }
}

async function doCancelAll() {
  if (!await confirmModal('Cancel all open orders?', '<p>Every working order will be cancelled.</p>', 'Cancel all', 'CANCEL')) return;
  try { const r = await api('/api/orders/cancel-all', { method: 'POST' });
    toast(`Cancelled ${r.cancelled.length}`, 'ok'); loadOrders(); }
  catch (e) { toast(e.message, 'err'); }
}

boot();
