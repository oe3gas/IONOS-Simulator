/* IONOS-Sim test lab page: plan editor, run control, live results. Vanilla JS, no build step. */
'use strict';
const $ = (id) => document.getElementById(id);
const API = '/api/v1';
const CHANNELS = ['WGN', 'MPG', 'MPM', 'MPP', 'MPD'];
const COLORS = ['#338ced', '#e76624', '#00a888', '#d28e05'];   // fixed order, dark-surface steps
const DASH = [[], [8, 5], [2, 4], [8, 4, 2, 4]];
const MARK = ['circle', 'triangle', 'square', 'diamond'];
const L = { lang: localStorage.getItem('ionos-lang') || 'en', plan: null, status: null, results: null };
const DE = {
  lab_sub: 'Modem-Testlabor', nav_live: 'Live-Kanal', nav_lab: 'Testlabor', start: 'Test starten', plan: 'Testplan',
  name: 'Name (Ergebnisordner)', modem: 'Modem', type: 'Typ', station_a: 'Station A (ruft, sendet): host:port',
  station_b: 'Station B (antwortet): host:port', calls: 'Rufzeichen A / B', time_scale: 'Beschleunigung (nur Fake)',
  data_port_note: 'Der Datenport ist Befehlsport + 1 (ARDOP-Standard 8515/8516, VARA 8300/8301). Nicht registrierte VARA-Versionen sind in der Geschwindigkeit begrenzt.', vara_bw: 'VARA-Bandbreite',
  control: 'Kanalsteuerung (zwei Einweg-Kanäle)', ctl_type: 'Wie', ctl_http: 'Zwei laufende ionos-serve-Instanzen',
  ctl_local: 'Zwei Kanäle in diesem Server (Geräte unten)', ctl_fake: 'Ohne Audio (nur Fake-Modem)',
  grid: 'Kanäle, SNR und Seeds', channels: 'Kanäle', paths: 'Pfade', ref_peak: 'Gleiche Spitzenleistung',
  ref_rms: 'Mittlere Leistung', snr_list: 'SNR-Werte in dB (3 kHz), durch Komma getrennt',
  seeds: 'Kanal-Seeds (z. B. 1-6 oder 1,2,5)', payloads: 'Nutzlast je SNR (Bytes)', conn_to: 'Zeitlimit Verbindungsaufbau (s)',
  check: 'Plan prüfen', json: 'Plan als JSON (alle Felder, mehrere Modems)', json_apply: 'JSON übernehmen',
  progress: 'Fortschritt', calibrating: 'Kalibrierung', stop: 'Nach dem laufenden Lauf anhalten', results: 'Ergebnisse: Bytes pro Minute',
  report: 'PDF-Report erstellen', no_results: 'Noch keine Ergebnisse',
  bpm_note: 'Bytes pro Minute = alle übertragenen Bytes / gesamte Sessionzeit eines Punkts, fehlgeschlagene Läufe zählen also gegen das Modem. Runs done = vollständige Übertragungen / Läufe.',
  tip_ref: 'Gleiche Spitzenleistung: Das SNR bezieht sich auf einen Sinus mit der Spitzenamplitude des Modems, Modems mit hohem Crestfaktor werden nicht bevorzugt. Mittlere Leistung: Bezug ist die mittlere Leistung des Modems.',
  tip_runto: 'Ein Lauf endet nach Basis + Nutzlast / Mindestrate Sekunden. Nicht fertige Läufe zählen mit ihrer Zeit.',
  runs: 'Läufe', hours: 'h in Echtzeit', of: 'von', recorded: 'bereits gespeichert', eta: 'Rest ca.',
};
const t = (k, en) => (L.lang === 'de' && DE[k]) || en;
function applyLang() {
  document.documentElement.lang = L.lang;
  document.querySelectorAll('[data-i18n]').forEach((e) => { if (!e.dataset.en) e.dataset.en = e.textContent; e.textContent = t(e.dataset.i18n, e.dataset.en); });
  document.querySelectorAll('[data-tip-i18n]').forEach((e) => { if (!e.dataset.tipEn) e.dataset.tipEn = e.dataset.tip; e.dataset.tip = t(e.dataset.tipI18n, e.dataset.tipEn); });
  document.querySelectorAll('[data-lang]').forEach((b) => b.classList.toggle('on', b.dataset.lang === L.lang));
  renderStatus(); renderResults();
}
async function api(method, path, body) {
  const res = await fetch(API + path, { method, headers: body ? { 'Content-Type': 'application/json' } : {}, body: body ? JSON.stringify(body) : undefined });
  let data = null;
  try { data = await res.json(); } catch (e) { /* empty */ }
  if (!res.ok) {
    const d = data && data.detail;
    const msg = typeof d === 'string' ? d : (d && d.message) ? d.message : Array.isArray(d) ? d.map((x) => x.msg).join('; ') : res.statusText;
    const err = new Error(msg); err.status = res.status; err.code = d && d.code; throw err;
  }
  return data;
}
function showError(msg) { const e = $('error-box'); e.textContent = msg || ''; e.hidden = !msg; }
const hp = (ep) => `${ep.host}:${ep.port}`;
function parseHp(s, fallbackPort) {
  const m = String(s).trim().match(/^([^:\s]+)(?::(\d+))?$/);
  if (!m) throw new Error(`"${s}": use host:port`);
  return { host: m[1], port: m[2] ? +m[2] : fallbackPort, data_port: null };
}
function parseList(s) {
  const out = [];
  String(s).split(',').map((x) => x.trim()).filter(Boolean).forEach((part) => {
    const r = part.match(/^(-?\d+)\s*-\s*(-?\d+)$/);
    if (r) { const a = +r[1], b = +r[2]; for (let i = a; a <= b ? i <= b : i >= b; i += a <= b ? 1 : -1) out.push(i); } else {
      const v = Number(part); if (Number.isNaN(v)) throw new Error(`"${part}" is not a number`); out.push(v);
    }
  });
  return out;
}
function seg(container, items, active, onClick) {
  container.textContent = '';
  items.forEach(([val, label]) => {
    const b = document.createElement('button'); b.type = 'button'; b.textContent = label;
    b.classList.toggle('on', active(val)); b.setAttribute('aria-pressed', active(val));
    b.onclick = () => onClick(val); container.appendChild(b);
  });
}

/* ------------------------------------------------------------------ plan <-> form */
function showBw(type) { $('vbw-field').hidden = type !== 'vara'; $('abw-field').hidden = type === 'vara'; }
function planToForm() {
  const p = L.plan, m = p.modems[0];
  $('m-name').value = m.name; $('m-type').value = m.type; $('m-a').value = hp(m.a); $('m-b').value = hp(m.b);
  $('m-calls').value = `${m.call_a} / ${m.call_b}`; $('m-bw').value = m.arqbw; $('m-ts').value = m.time_scale;
  $('ts-field').hidden = m.type !== 'fake';
  $('m-vbw').value = String(m.vara_bw || 2300); showBw(m.type);
  const c = p.control || {};
  $('c-type').value = c.type || 'http'; $('c-ab').value = c.a_to_b || ''; $('c-ba').value = c.b_to_a || '';
  const dv = (d) => (c.devices && c.devices[d]) ? `${c.devices[d].input} / ${c.devices[d].output}` : '';
  $('d-ab').value = dv('a_to_b'); $('d-ba').value = dv('b_to_a');
  $('c-http').hidden = $('c-type').value !== 'http'; $('c-local').hidden = $('c-type').value !== 'local';
  seg($('chs'), CHANNELS.map((x) => [x, x]), (v) => p.channels.includes(v), (v) => {
    formToPlan(); p.channels = p.channels.includes(v) ? p.channels.filter((x) => x !== v) : CHANNELS.filter((x) => x === v || p.channels.includes(x));
    planToForm();
  });
  seg($('paths'), [[2, '2'], [4, '4']], (v) => p.paths === v, (v) => { formToPlan(); p.paths = v; planToForm(); });
  $('ref').value = p.snr_reference; $('snrs').value = p.snr_db.join(', '); $('seeds').value = compactSeeds(p.seeds);
  renderPayloads();
  $('t-conn').value = p.connect_timeout_s; $('t-base').value = p.run_timeout_base_s; $('t-rate').value = p.run_timeout_min_rate_bps;
  $('json').value = JSON.stringify(p, null, 2);
}
function compactSeeds(s) {
  const sorted = [...s].sort((a, b) => a - b);
  const contiguous = sorted.every((v, i) => i === 0 || v === sorted[i - 1] + 1);
  return contiguous && sorted.length > 2 ? `${sorted[0]}-${sorted[sorted.length - 1]}` : s.join(', ');
}
function payloadFor(snr) {
  const tbl = L.plan.payload_bytes; if (tbl[String(snr)] !== undefined) return tbl[String(snr)];
  const keys = Object.keys(tbl).map(Number).filter((k) => k <= snr);
  return keys.length ? tbl[String(Math.max(...keys))] : 256;
}
function renderPayloads() {
  const box = $('pays'); box.textContent = '';
  let snrs = []; try { snrs = parseList($('snrs').value); } catch (e) { snrs = L.plan.snr_db; }
  snrs.forEach((s) => {
    const lab = document.createElement('label'); lab.textContent = `${s} dB`;
    const inp = document.createElement('input'); inp.type = 'number'; inp.min = 1; inp.step = 256; inp.dataset.snr = s; inp.value = payloadFor(s);
    lab.appendChild(inp); box.appendChild(lab);
  });
}
function formToPlan() {
  const p = L.plan, m = p.modems[0];
  m.name = $('m-name').value.trim() || 'ARDOP'; m.type = $('m-type').value;
  m.a = parseHp($('m-a').value, 8515); m.b = parseHp($('m-b').value, 8517);
  const calls = $('m-calls').value.split('/').map((x) => x.trim().toUpperCase()).filter(Boolean);
  if (calls.length === 2) { m.call_a = calls[0]; m.call_b = calls[1]; }
  m.arqbw = $('m-bw').value; m.vara_bw = +$('m-vbw').value; m.time_scale = m.type === 'fake' ? Math.max(1, +$('m-ts').value || 1) : 1.0;
  const ct = $('c-type').value;
  if (ct === 'http') p.control = { type: 'http', a_to_b: $('c-ab').value.trim(), b_to_a: $('c-ba').value.trim() };
  else if (ct === 'local') {
    const dev = (v) => { const [i, o] = v.split('/').map((x) => x.trim()); return { input: i || '', output: o || '' }; };
    p.control = { type: 'local', rate: 44100, devices: { a_to_b: dev($('d-ab').value), b_to_a: dev($('d-ba').value) } };
  } else p.control = { type: 'fake' };
  p.snr_reference = $('ref').value; p.snr_db = parseList($('snrs').value); p.seeds = parseList($('seeds').value);
  const pay = {}; document.querySelectorAll('#pays input').forEach((i) => { pay[String(i.dataset.snr)] = Math.max(1, Math.round(+i.value)); });
  if (Object.keys(pay).length) p.payload_bytes = pay;
  p.connect_timeout_s = +$('t-conn').value; p.run_timeout_base_s = +$('t-base').value; p.run_timeout_min_rate_bps = +$('t-rate').value;
  $('json').value = JSON.stringify(p, null, 2);
  return p;
}
async function checkPlan() {
  try {
    formToPlan();
    const r = await api('POST', '/lab/plan/check', { plan: L.plan });
    $('check-out').textContent = `${r.runs} ${t('runs', 'runs')}, ≈ ${(r.estimated_s / 3600).toFixed(1)} ${t('hours', 'h in real time')}`;
    showError(''); return true;
  } catch (e) { $('check-out').textContent = ''; showError(e.message); return false; }
}

/* ------------------------------------------------------------------ run control */
async function startStop() {
  const st = L.status && L.status.state;
  if (st === 'running') return;
  if (!(await checkPlan())) return;
  try {
    L.status = await api('POST', '/lab/start', { plan: L.plan, name: $('name').value.trim() });
    renderStatus(); pollSoon(500);
  } catch (e) { showError(e.message); }
}
async function stop() { try { L.status = await api('POST', '/lab/stop'); renderStatus(); } catch (e) { showError(e.message); } }
function renderStatus() {
  const s = L.status; if (!s) return;
  const pill = $('lab-pill'); pill.textContent = '■ ' + s.state;
  pill.className = 'pill' + (s.state === 'running' || s.state === 'stopping' ? ' running' : s.state === 'error' ? ' error' : '');
  const busy = s.state === 'running' || s.state === 'stopping';
  $('start-btn').disabled = busy; $('stop-btn').disabled = s.state !== 'running';
  const p = s.progress || {};
  const pct = p.total ? (100 * p.done / p.total) : 0;
  $('prog-bar').style.width = pct.toFixed(1) + '%';
  $('prog-text').textContent = p.total ? `${p.done} ${t('of', 'of')} ${p.total} ${t('runs', 'runs')}` + (p.recorded ? ` (+${p.recorded} ${t('recorded', 'already recorded')})` : '') : '—';
  if (busy && p.done > 0 && s.started_at) {
    const el = Date.now() / 1000 - s.started_at; const rest = el / p.done * (p.total - p.done);
    $('prog-eta').textContent = `${t('eta', 'about')} ` + (rest < 3600 ? `${Math.ceil(rest / 60)} min` : `${(rest / 3600).toFixed(1)} h`);
  } else $('prog-eta').textContent = '';
  const c = p.current;
  const st = p.status;
  $('current').textContent = (c ? `${c.modem} ${c.channel} ${c.snr_db} dB seed ${c.seed}, ${c.payload_bytes} B`
    : st ? t('calibrating', 'calibration') : (s.error || '—')) + (st ? `\n${st.text}` : '');
  const log = $('log'); const atEnd = log.scrollTop + log.clientHeight >= log.scrollHeight - 4;
  log.textContent = (s.log || []).join('\n'); if (atEnd) log.scrollTop = log.scrollHeight;
  $('root-note').textContent = s.root ? `Results: ${s.root}` : '';
}
let pollTimer = null;
function pollSoon(ms) { clearTimeout(pollTimer); pollTimer = setTimeout(poll, ms); }
let lastDone = -1;
async function poll() {
  try {
    L.status = await api('GET', '/lab/status'); renderStatus();
    const done = (L.status.progress || {}).done;
    if (done !== lastDone) { lastDone = done; await loadRuns(L.status.name); }
  } catch (e) { /* server gone: keep trying */ }
  const busy = L.status && (L.status.state === 'running' || L.status.state === 'stopping');
  pollSoon(busy ? 1500 : 5000);
}

/* ------------------------------------------------------------------ results */
async function loadRuns(prefer) {
  const r = await api('GET', '/lab/runs');
  const sel = $('res-name'); const cur = prefer || sel.value;
  sel.textContent = '';
  r.runs.forEach((x) => { const o = document.createElement('option'); o.value = x.name; o.textContent = `${x.name} (${x.runs})`; sel.appendChild(o); });
  if (r.runs.some((x) => x.name === cur)) sel.value = cur;
  await loadResults();
}
async function loadResults() {
  const name = $('res-name').value;
  if (!name) { L.results = null; renderResults(); return; }
  try { L.results = await api('GET', '/lab/results?name=' + encodeURIComponent(name)); } catch (e) { L.results = null; }
  const chSel = $('res-ch'); const cur = chSel.value; chSel.textContent = '';
  const chs = L.results ? CHANNELS.filter((c) => L.results.channels[c]).concat(Object.keys(L.results.channels).filter((c) => !CHANNELS.includes(c))) : [];
  chs.forEach((c) => { const o = document.createElement('option'); o.value = c; o.textContent = c; chSel.appendChild(o); });
  if (chs.includes(cur)) chSel.value = cur;
  if (name !== L.reportFor) $('report-link').hidden = true;
  renderResults();
}
function renderResults() {
  const tbl = $('res-table'); tbl.textContent = '';
  const r = L.results, ch = $('res-ch').value;
  const data = r && r.channels[ch];
  $('chart-note').hidden = !!data;
  drawChart(data, r ? r.modems : []);
  if (!data) return;
  const snrs = [...new Set(Object.values(data).flat().map((p) => p.snr_db_3k))].sort((a, b) => b - a);
  const head = tbl.createTHead().insertRow();
  [''].concat(snrs.map((s) => `${s} dB`)).forEach((h) => { const th = document.createElement('th'); th.textContent = h; head.appendChild(th); });
  const body = tbl.createTBody();
  const at = (m, s) => (data[m] || []).find((p) => p.snr_db_3k === s);
  r.modems.forEach((m) => {
    const row = body.insertRow(); row.insertCell().textContent = `${m} B/min`;
    snrs.forEach((s) => { const p = at(m, s); row.insertCell().textContent = p ? Math.round(p.bytes_per_min).toLocaleString('en-US') : '—'; });
  });
  r.modems.slice(1).forEach((m) => {
    const row = body.insertRow(); row.insertCell().textContent = `${r.modems[0]} / ${m}`;
    snrs.forEach((s) => { const a = at(r.modems[0], s), b = at(m, s); row.insertCell().textContent = a && b && a.bytes_per_min > 0 && b.bytes_per_min > 0 ? (a.bytes_per_min / b.bytes_per_min).toFixed(2) : '—'; });
  });
  r.modems.forEach((m) => {
    const row = body.insertRow(); row.insertCell().textContent = `${m} runs done`;
    snrs.forEach((s) => { const p = at(m, s); row.insertCell().textContent = p ? `${p.done}/${p.runs}` : '—'; });
  });
}
function marker(ctx, kind, x, y, r) {
  ctx.beginPath();
  if (kind === 'circle') ctx.arc(x, y, r, 0, 2 * Math.PI);
  else if (kind === 'square') ctx.rect(x - r, y - r, 2 * r, 2 * r);
  else if (kind === 'triangle') { ctx.moveTo(x, y - r * 1.2); ctx.lineTo(x + r * 1.1, y + r * 0.8); ctx.lineTo(x - r * 1.1, y + r * 0.8); ctx.closePath(); }
  else { ctx.moveTo(x, y - r * 1.3); ctx.lineTo(x + r, y); ctx.lineTo(x, y + r * 1.3); ctx.lineTo(x - r, y); ctx.closePath(); }
  ctx.fill(); ctx.strokeStyle = '#0f1419'; ctx.lineWidth = 2; ctx.stroke();
}
function drawChart(data, modems) {
  const cv = $('chart'), dpr = window.devicePixelRatio || 1;
  const W = cv.clientWidth, H = cv.clientHeight; cv.width = W * dpr; cv.height = H * dpr;
  const ctx = cv.getContext('2d'); ctx.setTransform(dpr, 0, 0, dpr, 0, 0); ctx.clearRect(0, 0, W, H);
  if (!data) return;
  const pts = Object.values(data).flat();
  const snrs = [...new Set(pts.map((p) => p.snr_db_3k))].sort((a, b) => b - a);
  const ymax = Math.max(100, ...pts.map((p) => p.bytes_per_min)) * 1.1;
  const Lm = 64, R = 130, T = 14, B = 34, pw = W - Lm - R, ph = H - T - B;
  const sx = (s) => snrs.length < 2 ? Lm + pw / 2 : Lm + pw * (snrs[0] - s) / (snrs[0] - snrs[snrs.length - 1]);
  const sy = (v) => T + ph * (1 - v / ymax);
  ctx.font = '11px system-ui, sans-serif'; ctx.fillStyle = '#9aa7b4'; ctx.strokeStyle = '#2a333d'; ctx.lineWidth = 1;
  const step = Math.pow(10, Math.floor(Math.log10(ymax / 4))); const ys = [1, 2, 5].map((k) => k * step).find((v) => ymax / v <= 6) || step * 10;
  ctx.textAlign = 'right'; ctx.textBaseline = 'middle';
  for (let v = 0; v <= ymax; v += ys) { ctx.beginPath(); ctx.moveTo(Lm, sy(v)); ctx.lineTo(Lm + pw, sy(v)); ctx.stroke(); ctx.fillText(Math.round(v).toLocaleString('en-US'), Lm - 6, sy(v)); }
  ctx.textAlign = 'center'; ctx.textBaseline = 'top';
  snrs.forEach((s) => ctx.fillText(String(s), sx(s), T + ph + 6));
  ctx.fillText('SNR (dB in 3 kHz)', Lm + pw / 2, T + ph + 20);
  modems.forEach((m, i) => {
    const series = (data[m] || []).slice().sort((a, b) => b.snr_db_3k - a.snr_db_3k);
    if (!series.length) return;
    const col = COLORS[i % COLORS.length];
    ctx.strokeStyle = col; ctx.lineWidth = 2; ctx.setLineDash(DASH[i % DASH.length]); ctx.beginPath();
    series.forEach((p, j) => (j ? ctx.lineTo : ctx.moveTo).call(ctx, sx(p.snr_db_3k), sy(p.bytes_per_min))); ctx.stroke(); ctx.setLineDash([]);
    ctx.fillStyle = col; series.forEach((p) => marker(ctx, MARK[i % MARK.length], sx(p.snr_db_3k), sy(p.bytes_per_min), 4.5));
  });
  // legend to the right of the plot: line style, marker and name
  ctx.textAlign = 'left'; ctx.textBaseline = 'middle'; ctx.font = '12px system-ui, sans-serif';
  modems.forEach((m, i) => {
    const y = T + 12 + i * 20, x = Lm + pw + 14;
    ctx.strokeStyle = COLORS[i % COLORS.length]; ctx.lineWidth = 2; ctx.setLineDash(DASH[i % DASH.length]);
    ctx.beginPath(); ctx.moveTo(x, y); ctx.lineTo(x + 26, y); ctx.stroke(); ctx.setLineDash([]);
    ctx.fillStyle = COLORS[i % COLORS.length]; marker(ctx, MARK[i % MARK.length], x + 13, y, 4);
    ctx.fillStyle = '#e6edf3'; ctx.fillText(m, x + 32, y);
  });
}
async function makeReport() {
  const name = $('res-name').value; if (!name) return;
  $('report-btn').disabled = true;
  try {
    const r = await api('POST', '/lab/report', { name });
    const a = $('report-link'); a.href = r.pdf + '&t=' + Date.now(); a.textContent = `${name}-report.pdf`; a.hidden = false; L.reportFor = name; showError('');
  } catch (e) { showError(e.message); }
  $('report-btn').disabled = false;
}

/* ------------------------------------------------------------------ init */
function wire() {
  $('start-btn').onclick = startStop; $('stop-btn').onclick = stop; $('check-btn').onclick = checkPlan;
  $('m-type').onchange = () => {
    const ty = $('m-type').value; showBw(ty);
    const ports = ty === 'vara' ? ['8300', '8310'] : ['8515', '8517'];
    [['m-a', 0], ['m-b', 1]].forEach(([id, i]) => { const v = $(id).value; if (/:(8515|8517|8300|8310)$/.test(v)) $(id).value = v.replace(/:\d+$/, ':' + ports[i]); });
    if (ty === 'vara' && !$('m-name').value.toUpperCase().includes('VARA')) $('m-name').value = 'VARA';
    if (ty === 'ardop' && $('m-name').value === 'VARA') $('m-name').value = 'ARDOP';
    $('ts-field').hidden = $('m-type').value !== 'fake'; if ($('m-type').value === 'fake') { $('c-type').value = 'fake'; if (+$('m-ts').value <= 1) $('m-ts').value = 200; } $('c-type').onchange(); };
  $('c-type').onchange = () => { $('c-http').hidden = $('c-type').value !== 'http'; $('c-local').hidden = $('c-type').value !== 'local'; };
  $('snrs').onchange = () => { try { formToPlan(); } catch (e) { /* shown on check */ } renderPayloads(); };
  $('json-toggle').onclick = () => { const b = $('json-box'); b.hidden = !b.hidden; $('json-toggle').firstChild.textContent = b.hidden ? '▸ ' : '▾ '; try { formToPlan(); } catch (e) { /* keep */ } };
  $('json-apply').onclick = () => { try { L.plan = JSON.parse($('json').value); planToForm(); checkPlan(); } catch (e) { showError('JSON: ' + e.message); } };
  $('res-name').onchange = loadResults; $('res-ch').onchange = renderResults; $('report-btn').onclick = makeReport;
  document.querySelectorAll('[data-lang]').forEach((b) => { b.onclick = () => { L.lang = b.dataset.lang; localStorage.setItem('ionos-lang', L.lang); applyLang(); }; });
  window.addEventListener('resize', renderResults);
}
async function init() {
  wire();
  const saved = localStorage.getItem('ionos-lab-plan');
  L.plan = saved ? JSON.parse(saved) : await api('GET', '/lab/plan/default');
  if (!saved) L.plan.control = { type: 'http', a_to_b: 'http://127.0.0.1:8765', b_to_a: 'http://127.0.0.1:8766' };
  planToForm(); applyLang();
  document.addEventListener('change', () => { try { formToPlan(); localStorage.setItem('ionos-lab-plan', JSON.stringify(L.plan)); } catch (e) { /* invalid input */ } });
  await poll();
}
init().catch((e) => showError(e.message));
