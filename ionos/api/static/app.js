/* IONOS-Sim web GUI. Plain JavaScript, no build step, no external libraries.
 * All values come from the local API (/api/v1); nothing shown here is invented.
 */
'use strict';

const $ = (id) => document.getElementById(id);
const API = '/api/v1';

const S = {
  lang: localStorage.getItem('ionos.lang') || 'en',
  opts: null, channels: [], devices: [], devicesInfo: null,
  route: 0, configs: [null, null], generation: null,
  rate: 44100, allowRs: false, routing: 'LR', block: 256, inDev: 'simulated', outDev: 'simulated',
  snap: null, view: 'spectrum', history: [], waterfall: [], toneOn: false,
};

/* ------------------------------------------------------------------ i18n */
const DE = {
  nav_live: 'Live-Kanal', nav_lab: 'Testlabor',
  stopped: 'Gestoppt', running: 'Läuft', error: 'Fehler', profile: 'Profil', seed: 'Seed',
  blocked: 'Start gesperrt: Resampling freigeben oder Gerät auf 44100 Hz stellen',
  step1: 'Audioquelle & Ziel wählen', step2: 'Kanalprofil wählen', step3: 'SNR einstellen', step4: 'Start',
  audio_io: 'Audio Ein-/Ausgang', input_device: 'Eingangsgerät', output_device: 'Ausgangsgerät',
  device_rate: 'Geräte-Abtastrate', rate_mismatch: 'Abtastraten passen nicht',
  rate_help: 'Der Kern läuft mit 44100 Hz. Stelle das Gerät (oder virtuelle Kabel) in den Soundeinstellungen des Betriebssystems auf 44100 Hz oder gib das Resampling ausdrücklich frei.',
  allow_rs: 'Resampling für diese Sitzung freigeben (wird in Status und Ergebnissen angezeigt)',
  routing: 'Routing', in_level: 'Eingangspegel (RMS / Spitze)', out_level: 'Ausgangspegel (RMS / Spitze)',
  in_target: 'Ziel ≈ −12,7 dBFS RMS für das Nenn-SNR (Compatibility)', in_gain: 'Eingangsverstärkung',
  out_gain: 'Ausgangsverstärkung', tone: 'Testton',
  mute_note: 'Der Ausgang startet stumm. Erst freigeben, wenn das Routing keine Rückkopplung enthält.',
  channel: 'Kanal', dsp_profile: 'DSP-Profil', channel_model: 'Kanalmodell', snr_target: '(Soll, in Kanalbandbreite)',
  bandwidth: 'Bandbreite', paths: 'Pfade', paths_wgn: 'Pfade ohne Wirkung: WGN ist ein einzelner direkter Pfad ohne Fading.',
  measurements: 'Messwerte', hover_note: 'Unterstrichene Begriffe zeigen beim Darüberfahren ihre Bedeutung. Messwerte gibt es nur, solange Audio läuft.',
  signal_flow: 'Signalfluss', active: 'aktiv', bypassed: 'umgangen / aus', displays: 'Anzeigen',
  advanced: 'Erweiterte Einstellungen', flat_fade: 'Flat Fade', offset_fm: 'Frequenzversatz / FM',
  repro: 'Reproduzierbarkeit', master_seed: 'Master-Seed', noise_on: 'Rauschen ein',
  reset: 'Engines neu starten (gleicher Seed)', engine_cal: 'Engine & Kalibrierung', block_size: 'Blockgröße',
  tip_rate: 'Abtastrate des Geräts bzw. virtuellen Kabels. Der DSP-Kern läuft immer mit 44100 Hz. Jede andere Rate braucht einen Resampler, der Latenz hinzufügt und nie unbemerkt eingeschaltet wird.',
  tip_snr: 'Signal-Rausch-Abstand: Langzeit-Signalleistung zu Rauschleistung in der Kanalbandbreite (3 oder 6 kHz). Das ist der Sollwert; der gemessene Wert steht unter Messwerte.',
  tip_gen: 'Konfigurationsgeneration: von der GUI angefordert / vom DSP angewendet. Gleiche Werte bedeuten, der DSP rechnet genau das, was du siehst.',
  tip_routing: 'LR: Links und rechts werden wie beim Original (Halbduplex) gemischt, das Kanalsignal geht an beide Ausgänge. L oder R: nur ein Eingang. Duplex: zwei unabhängige Kanäle, links -> Ausgang 1, rechts -> Ausgang 2.',
};
const t = (key, en) => (S.lang === 'de' && DE[key]) || en;
function applyLang() {
  document.documentElement.lang = S.lang;
  document.querySelectorAll('[data-i18n]').forEach((el) => {
    if (!el.dataset.en) el.dataset.en = el.textContent;
    el.textContent = t(el.dataset.i18n, el.dataset.en);
  });
  document.querySelectorAll('[data-tip-i18n]').forEach((el) => {
    if (!el.dataset.tipEn) el.dataset.tipEn = el.dataset.tip;
    el.dataset.tip = t(el.dataset.tipI18n, el.dataset.tipEn);
  });
  document.querySelectorAll('[data-lang]').forEach((b) => b.classList.toggle('on', b.dataset.lang === S.lang));
  renderAll();
}

/* ------------------------------------------------------------------ helpers */
async function api(method, path, body) {
  const res = await fetch(API + path, {
    method, headers: body ? { 'Content-Type': 'application/json' } : {},
    body: body ? JSON.stringify(body) : undefined,
  });
  let data = null;
  try { data = await res.json(); } catch (e) { /* empty */ }
  if (!res.ok) {
    const d = data && data.detail;
    const msg = typeof d === 'string' ? d : (d && d.message) ? d.message : Array.isArray(d) ? d.map((x) => x.msg).join('; ') : res.statusText;
    const err = new Error(msg); err.status = res.status; err.code = d && d.code; throw err;
  }
  return data;
}
function toast(msg, ms = 5000) {
  const el = $('toast'); el.textContent = msg; el.hidden = false;
  clearTimeout(toast.timer); toast.timer = setTimeout(() => { el.hidden = true; }, ms);
}
function showError(msg) { const el = $('error-box'); el.textContent = msg || ''; el.hidden = !msg; }
const fmt = (v, d = 1) => (v === null || v === undefined || Number.isNaN(v)) ? 'n/a' : Number(v).toFixed(d);
const g = (v) => String(+Number(v).toFixed(6));
const cfg = () => S.configs[S.route];
const compat = () => cfg() && cfg().profile === 'compatibility';
const running = () => S.snap && S.snap.state === 'running';
function el(tag, attrs = {}, ...kids) {
  const e = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs)) {
    if (k === 'class') e.className = v;
    else if (k.startsWith('on')) e.addEventListener(k.slice(2), v);
    else if (v === true) e.setAttribute(k, '');
    else if (v !== false && v !== null && v !== undefined) e.setAttribute(k, v);
  }
  for (const k of kids) if (k !== null && k !== undefined) e.append(k);
  return e;
}
function fillSelect(sel, items, value) {
  sel.replaceChildren(...items.map(([v, label]) => el('option', { value: v }, label)));
  if (value !== undefined) sel.value = String(value);
}

/* ------------------------------------------------------------------ config changes */
async function putConfig(changes, route = S.route) {
  try {
    const r = await api('PUT', '/config?route=' + route, changes);
    S.configs[route] = r.config; S.generation = r.generation;
    showError('');
  } catch (e) {
    toast((S.lang === 'de' ? 'Nicht übernommen: ' : 'Not applied: ') + e.message, 7000);
    const r = await api('GET', '/config?route=' + route); S.configs[route] = r.config;
  }
  renderAll(); loadFlow();
}
function pickProfile(p) {
  const c = cfg(); if (c.profile === p) return;
  const ch = { profile: p };
  if (p === 'compatibility') {
    ch.snr_db = Math.round(c.snr_db); ch.signal_rms_dbfs = null; ch.custom_paths = null;
    ch.snr_reference = 'rms'; ch.signal_peak_dbfs = null;
    ch.fade_depth_db = Math.round(c.fade_depth_db);
    const near = (v, set) => set.reduce((a, b) => Math.abs(b - v) < Math.abs(a - v) ? b : a, set[0]);
    ch.fade_rate_hz = near(c.fade_rate_hz, S.opts.rates_hz); ch.fm_rate_hz = near(c.fm_rate_hz, S.opts.rates_hz);
    ch.fm_deviation_hz = near(c.fm_deviation_hz, S.opts.fm_deviations_hz); ch.offset_hz = Math.round(c.offset_hz);
    if (c.channel === 'CUSTOM') ch.channel = 'MPG';
    if ((ch.channel || c.channel) !== 'WGN') { ch.offset_hz = 0; ch.fm_deviation_hz = 0; }
  } else { ch.startup = 'warm'; }
  putConfig(ch);
}
function pickChannel(id) {
  const ch = { channel: id };
  if (compat() && id !== 'WGN') { ch.offset_hz = 0; ch.fm_deviation_hz = 0; }
  putConfig(ch);
}

/* ------------------------------------------------------------------ render: channel card */
function renderChannel() {
  const c = cfg(); if (!c) return;
  const isC = compat(); const wgn = c.channel === 'WGN';
  $('profile-name').textContent = isC ? 'Compatibility' : 'Scientific';
  $('seed-val').textContent = c.seed;
  const profs = [
    ['compatibility', 'IONOS Compatibility', 'Bit-faithful emulation of the IONOS 2.06 firmware DSP'],
    ['scientific', 'Scientific Watterson', 'Normalised channel and noise power, true Gaussian processes'],
    ['vhf', 'VHF/UHF Mobile · planned', 'Planned (step 8): Rayleigh/Rice, COST-207 presets'],
  ];
  $('profiles').replaceChildren(...profs.map(([id, label, tip]) => el('button', {
    type: 'button', class: 'tip' + (c.profile === id ? ' on' : ''), 'data-tip': tip, disabled: id === 'vhf',
    'aria-pressed': String(c.profile === id), onclick: () => pickProfile(id) }, label)));
  $('profile-help').textContent = isC
    ? t('ph_c', 'Reproduces the IONOS 2.06 hardware. SNR depends on the input level (nominal at ≈ −12.7 dBFS RMS, 3 kHz).')
    : t('ph_s', 'Physically normalised power. SNR is absolute after calibration.');
  $('channels').replaceChildren(...S.channels.map((ch) => {
    const std = ch.standard[c.paths] || ch.standard['2'];
    const meta = ch.id === 'WGN' ? 'direct path' : `${ch.spread_hz} Hz · ${ch.delays_ms[c.paths].join(' / ')} ms`;
    const badge = ch.id === 'WGN' ? null : std.itu_r_f1487
      ? el('span', { class: 'badge itu', title: 'ITU-R F.1487 ' + std.itu_r_f1487 }, 'F.1487')
      : el('span', { class: 'badge', title: std.note }, 'IONOS');
    return el('button', { type: 'button', class: 'chbtn tip' + (c.channel === ch.id ? ' on' : ''),
      'data-tip': ch.tip + (std.itu_r_f1487 ? ' Matches ITU-R F.1487 ' + std.itu_r_f1487 + '.' : (ch.id === 'WGN' ? '' : ' ' + std.note + '.')),
      'aria-pressed': String(c.channel === ch.id), onclick: () => pickChannel(ch.id) },
      el('span', { class: 'id ab' }, ch.id), el('span', { class: 'desc' }, ch.description), badge, el('span', { class: 'meta' }, meta));
  }));
  if (c.channel === 'CUSTOM') $('channels').append(el('span', { class: 'small muted' }, 'CUSTOM paths (set via API / config file).'));
  for (const id of ['snr-num', 'snr-range']) { $(id).step = isC ? '1' : '0.5'; $(id).value = c.snr_db; }
  const r3 = c.snr_db + 10 * Math.log10(c.bandwidth_hz / 3000);
  $('snr-note').textContent = `= ${r3.toFixed(1)} dB ${t('in3k', 'referred to 3 kHz')} · ${t('in25', 'in 2500 Hz (WSJT)')}: ${(c.snr_db + 10 * Math.log10(c.bandwidth_hz / 2500)).toFixed(1)} dB`;
  $('bws').replaceChildren(...[3000, 6000].map((b) => el('button', { type: 'button', class: c.bandwidth_hz === b ? 'on' : '',
    'aria-pressed': String(c.bandwidth_hz === b), onclick: () => putConfig({ bandwidth_hz: b }) }, b / 1000 + ' kHz')));
  $('pathopts').replaceChildren(...[2, 4].map((n) => el('button', { type: 'button', class: c.paths === n && !wgn ? 'on' : '',
    disabled: wgn || c.channel === 'CUSTOM', onclick: () => putConfig({ paths: n }) }, n + ' ' + t('paths_l', 'paths'))));
  $('paths-note').hidden = !wgn;
  const chInfo = S.channels.find((x) => x.id === c.channel);
  const std = chInfo && (chInfo.standard[c.paths] || chInfo.standard['2']);
  $('std-note').textContent = !std || wgn ? '' : std.itu_r_f1487 ? `ITU-R F.1487: ${std.itu_r_f1487}` : std.note;
  $('std-note').className = 'small ' + (std && std.itu_r_f1487 ? 'accent-text' : 'muted');
  // route tabs for duplex
  const duplex = S.routing === 'duplex';
  $('route-tabs').hidden = !duplex;
  if (duplex) $('route-tabs').replaceChildren(...[0, 1].map((r) => el('button', { type: 'button', class: S.route === r ? 'on' : '',
    onclick: () => { S.route = r; renderAll(); loadFlow(); } }, r === 0 ? 'A: L -> out 1' : 'B: R -> out 2')));
}

/* ------------------------------------------------------------------ render: advanced */
function renderAdvanced() {
  const c = cfg(); if (!c || !S.opts) return;
  const isC = compat();
  $('fade-depth').value = c.fade_depth_db; $('fade-depth').step = isC ? '1' : '0.1';
  const disc = (selId, numId, set, v, unit) => {
    $(selId).hidden = !isC; $(numId).hidden = isC;
    fillSelect($(selId), set.map((x) => [x, g(x) + ' ' + unit + (x === 0 ? ' (off)' : '')]), v);
    $(numId).value = v;
  };
  disc('fade-rate', 'fade-rate-num', S.opts.rates_hz, c.fade_rate_hz, 'Hz');
  disc('fm-dev', 'fm-dev-num', S.opts.fm_deviations_hz, c.fm_deviation_hz, 'Hz');
  disc('fm-rate', 'fm-rate-num', S.opts.rates_hz, c.fm_rate_hz, 'Hz');
  $('offset').value = c.offset_hz; $('offset').step = isC ? '1' : '0.1';
  const offDis = isC && c.channel !== 'WGN';
  $('offset-fs').disabled = offDis;
  $('offset-note').textContent = offDis
    ? t('off_dis', 'Disabled: in the Compatibility profile offset/FM only apply to WGN (as on the hardware).')
    : t('off_hint', 'Positive offset raises the frequency: 1500 Hz + 100 Hz -> 1600 Hz.');
  $('offset-note').className = 'small ' + (offDis ? 'warn-text' : 'muted');
  $('seed').value = c.seed; $('noise-en').checked = c.noise_enabled;
  const peak = c.snr_reference === 'peak';
  $('ref-field').hidden = isC; $('snr-ref').value = c.snr_reference;
  $('cal-field').hidden = isC || peak; $('peak-field').hidden = isC || !peak;
  $('sig-rms').value = c.signal_rms_dbfs === null ? '' : c.signal_rms_dbfs;
  $('sig-peak').value = c.signal_peak_dbfs === null ? '' : c.signal_peak_dbfs;
  $('cal-note').textContent = isC
    ? t('cal_c', 'Compatibility: no calibration; the SNR depends on the input level like on the hardware.')
    : (c.signal_rms_dbfs === null ? `Auto: measured over ${c.calibration_s} s of signal, then frozen.` : 'Fixed reference level.');
  const gl = S.opts.gain_levels;
  fillSelect($('in-gain'), gl.map((x, i) => [i, `100 × ${g(x)} = ${g(100 * x)}`]), c.ch1_in_level);
  fillSelect($('out-gain'), gl.map((x, i) => [i, g(x)]), c.ch1_out_level);
}

/* ------------------------------------------------------------------ render: I/O + header */
function renderIO() {
  const rc = S.rateCheck;
  const native = S.rate === 44100;
  $('rate-text').textContent = native ? '✓ ' + t('native', 'native, no resampling')
    : `${S.rate} -> 44100 -> ${S.rate} Hz · ` + (S.allowRs ? t('rs_ok', 'resampling allowed') : t('rs_need', 'needs approval'));
  $('rate-text').className = 'small ' + (native ? 'v ok' : 'warn-text strong');
  $('rs-box').hidden = native;
  if (rc) $('rs-summary').textContent = rc.summary.replace(/^rates: /, '');
  $('allow-rs').checked = S.allowRs;
  const blocked = !native && !S.allowRs && !running();
  $('blocked-note').hidden = !blocked;
  const rb = $('run-btn');
  rb.textContent = running() ? 'Stop' : 'Start';
  rb.classList.toggle('stop', running());
  rb.disabled = blocked;
  rb.title = blocked ? t('blocked', 'Start blocked: approve resampling or set the device to 44100 Hz') : '';
  const lock = running();
  for (const id of ['in-dev', 'out-dev', 'rate', 'routing', 'block', 'allow-rs']) $(id).disabled = lock;
  const muted = S.snap ? S.snap.muted : true;
  $('mute-btn').textContent = muted ? t('muted_btn', 'Output muted – unmute') : t('mute_btn', 'Mute output');
  $('mute-btn').classList.toggle('warn', muted);
  $('tone-btn').classList.toggle('warn', S.toneOn);
  // steps
  $('st1').classList.add('done'); $('st2').classList.add('done'); $('st3').classList.add('done');
  $('st1').textContent = '✓ 1'; $('st2').textContent = '✓ 2'; $('st3').textContent = '✓ 3';
  $('st4').classList.toggle('done', running()); $('st4').textContent = running() ? '✓ 4' : '4';
}

function renderHeader() {
  const s = S.snap; const st = s ? s.state : 'stopped';
  const pill = $('status-pill');
  pill.className = 'pill ' + (st === 'running' ? 'running' : st === 'error' ? 'error' : '');
  pill.textContent = st === 'running' ? '● ' + t('running', 'Running') : st === 'error' ? '▲ ' + t('error', 'Error') : '■ ' + t('stopped', 'Stopped');
  const tel = s && s.telemetry; const r = tel && tel.routes[Math.min(S.route, tel.routes.length - 1)];
  $('gen-val').textContent = r ? `${r.requested_generation} / ${r.applied_generation}` : `${S.generation ?? '–'} / –`;
  if (s && s.error) showError(s.error);
}

/* ------------------------------------------------------------------ metrics */
function metric(label, tip, value, sub, cls = '') {
  return el('div', { class: 'metric' }, el('span', { class: 'lbl' }, el('span', { class: 'ab tip', tabindex: '0', 'data-tip': tip }, label)),
    el('span', { class: 'v ' + cls }, value), el('span', { class: 's' }, sub));
}
function renderMetrics() {
  const s = S.snap; const tel = s && s.telemetry; const c = cfg(); if (!c) return;
  const on = running() && tel;
  const r = on ? tel.routes[Math.min(S.route, tel.routes.length - 1)] : null;
  const meas = r && r.snr_measured_db !== null ? fmt(r.snr_measured_db) + ' dB' : 'n/a';
  const lb = on ? tel.latency_breakdown_ms : null;
  const crest = on && tel.output_rms_dbfs[0] !== null && tel.output_peak > 0 ? 20 * Math.log10(tel.output_peak) - tel.output_rms_dbfs[0] : null;
  const items = [
    metric(t('m_snr', 'SNR target / measured'), 'Target = set value. Measured = long-term ratio of the signal and noise components in the channel band since the last change. Not available during transmit pauses.',
      `${g(c.snr_db)} / ${meas}`, !on ? t('na_stopped', 'not available while stopped') : c.snr_reference === 'peak' ? `equal peak power · 3 kHz: ${fmt(r.snr_target_db_3khz)} / ${fmt(r.snr_measured_db_3khz)} dB` : on ? `${c.bandwidth_hz} Hz band · 3 kHz: ${fmt(r.snr_target_db_3khz)} / ${fmt(r.snr_measured_db_3khz)} dB` : t('na_stopped', 'not available while stopped')),
    metric(t('m_lat', 'Latency (internal)'), 'From the input callback to the output callback inside the simulator: buffers + resamplers + DSP. Device drivers and virtual cables add more.',
      on ? fmt(tel.latency_ms) + ' ms' : '—', lb ? `in ${fmt(lb.input_buffer)} · DSP ${fmt(lb.engine)} · rs ${fmt(lb.resampler_in + lb.resampler_out)} · out ${fmt(lb.output_buffer + lb.route_buffer)}` : '—'),
    metric(t('m_clip', 'Clipping'), 'Samples at full scale (±1) at the output since start. With clipping there is no SNR guarantee; reduce the input gain.',
      on ? String(tel.clipped_samples) : '—', t('since_start', 'samples since start'), on ? (tel.clipped_samples ? 'bad' : 'ok') : ''),
    metric('XRuns', 'Output underflow (no data, silence inserted), input overflow (data dropped) and device xruns.',
      on ? `${tel.output_underflow_frames} / ${tel.input_overflow_frames} / ${tel.callback_xruns}` : '—', 'underflow / overflow / device',
      on ? (tel.output_underflow_frames + tel.input_overflow_frames + tel.callback_xruns ? 'warn' : 'ok') : ''),
    metric(t('m_cpu', 'DSP load'), 'Processing time of the DSP worker relative to real time. Above 100 % audio drops out.',
      on ? Math.round(100 * tel.dsp_load) + ' %' : '—', 'Python reference core', on && tel.dsp_load > 0.8 ? 'warn' : ''),
    metric(t('m_crest', 'Crest factor out'), 'Peak-to-RMS ratio of the output. High values mean peaky signals (e.g. OFDM modems) that clip more easily.',
      crest === null ? '—' : fmt(crest) + ' dB', 'peak / RMS'),
    metric(t('m_drift', 'Drift corrections'), 'Separate input and output devices drift apart. Frames dropped / inserted to keep the buffer bounded.',
      on ? `${tel.drift_dropped_frames} / ${tel.drift_inserted_frames}` : '—', 'frames dropped / inserted', on && (tel.drift_dropped_frames + tel.drift_inserted_frames) ? 'warn' : ''),
    metric(t('m_rs', 'Resampling'), 'Every sample-rate conversion in use. The core always runs at 44100 Hz.',
      on ? (tel.resampling.length ? `${tel.device_rate} <-> 44100` : 'none') : (S.rate === 44100 ? 'none' : 'pending'), on ? (tel.resampling.length ? 'approved, in use' : 'native 44100 Hz') : '',
      on && tel.resampling.length ? 'warn' : 'ok'),
  ];
  $('metrics').replaceChildren(...items);
}

function renderMeters() {
  const tel = running() && S.snap.telemetry;
  const lvl = (rms, peak) => rms === null || rms === undefined ? '—' : `${fmt(rms)} / ${fmt(20 * Math.log10(Math.max(peak, 1e-9)))} dBFS`;
  const width = (db) => db === null || db === undefined ? 0 : Math.max(0, Math.min(100, (db + 60) / 60 * 100));
  if (!tel) {
    $('in-level').textContent = '—'; $('out-level').textContent = '—';
    $('in-bar').style.width = '0'; $('out-bar').style.width = '0'; $('in-hint').textContent = ''; return;
  }
  const inDb = tel.input_rms_dbfs.filter((v) => v !== null);
  const inMax = inDb.length ? Math.max(...inDb) : null;
  $('in-level').textContent = inMax === null ? '—' : `${fmt(inMax)} dBFS RMS`;
  $('in-bar').style.width = width(inMax) + '%';
  const outDb = tel.output_rms_dbfs[0];
  $('out-level').textContent = S.snap.muted ? 'muted' : lvl(outDb, tel.output_peak);
  $('out-bar').style.width = (S.snap.muted ? 0 : width(outDb)) + '%';
  $('out-bar').classList.toggle('hot', tel.output_peak >= 1);
  if (inMax !== null && compat()) {
    const d = inMax - (cfg().bandwidth_hz === 6000 ? -10.4 : -12.7);
    $('in-hint').textContent = (Math.abs(d) <= 1 ? 'OK ' : '') + `(${d >= 0 ? '+' : ''}${d.toFixed(1)} dB)`;
    $('in-hint').className = Math.abs(d) <= 1 ? 'v ok' : 'warn-text';
  } else $('in-hint').textContent = '';
}

/* ------------------------------------------------------------------ signal flow */
async function loadFlow() {
  try {
    const f = await api('GET', `/flow?route=${S.route}&rate=${S.rate}`);
    S.flow = f; renderFlow();
  } catch (e) { /* config may be in flux */ }
}
function renderFlow() {
  const f = S.flow; if (!f) return;
  const run = running();
  $('flow').replaceChildren(...f.blocks.map((b) => el('div', { class: 'blk' + (b.active ? (run ? ' live' : '') : ' off'), title: b.tip, tabindex: '0' },
    el('span', { class: 'bn' }, b.name), ...b.values.map((v) => el('span', { class: 'bv' }, v)),
    el('span', { class: 'bs' }, b.active ? (b.name === 'Output gain' && S.snap && S.snap.muted ? 'muted' : (run ? 'active' : 'ready')) : b.state))));
  const n = f.noise;
  $('noise-blk').className = 'blk noise' + (n.active ? (run ? ' live' : '') : ' off');
  $('noise-blk').title = n.tip;
  $('noise-blk').replaceChildren(el('span', { class: 'bn' }, 'Noise source -> Sum'), ...n.values.map((v) => el('span', { class: 'bv' }, v)),
    el('span', { class: 'bs' }, n.active ? (run ? 'active' : 'ready') : 'off'));
  $('flow-note').textContent = f.note;
  const gen = S.snap && S.snap.telemetry ? S.snap.telemetry.routes[Math.min(S.route, S.snap.telemetry.routes.length - 1)].applied_generation : null;
  $('flow-sub').textContent = `${compat() ? 'Compatibility' : 'Scientific'} profile · ${gen ? 'applied gen ' + gen + ' · ' : ''}hover a block for details`;
}

/* ------------------------------------------------------------------ displays */
const VIEWS = [['spectrum', 'Spectrum in/out'], ['waterfall', 'Waterfall'], ['time', 'SNR & level vs time'], ['coef', 'Path coefficients']];
function renderViews() {
  const wgn = cfg() && cfg().channel === 'WGN';
  $('views').replaceChildren(...VIEWS.map(([id, label]) => el('button', { type: 'button', class: S.view === id ? 'on' : '',
    disabled: id === 'coef', title: id === 'coef' ? 'Planned: needs a coefficient tap in the engines' + (wgn ? ' (WGN has no fading paths)' : '') : '',
    onclick: () => { S.view = id; renderViews(); drawPlot(); } }, label)));
}
function drawPlot() {
  const cv = $('plot'); const ctx = cv.getContext('2d');
  const dpr = window.devicePixelRatio || 1; const W = cv.clientWidth, H = cv.clientHeight;
  if (cv.width !== W * dpr) { cv.width = W * dpr; cv.height = H * dpr; }
  ctx.setTransform(dpr, 0, 0, dpr, 0, 0); ctx.clearRect(0, 0, W, H);
  const note = $('plot-note'); const legend = $('plot-legend');
  const sp = running() && S.snap.spectrum;
  const setNote = (txt) => note.replaceChildren(...(txt ? [el('span', {}, txt)] : []));
  if (!running()) { setNote(t('stopped_plot', 'Stopped – no live data. Press Start to stream telemetry (10 Hz).')); legend.replaceChildren(); grid(ctx, W, H); return; }
  setNote('');
  const L = 44, B = 22, pw = W - L - 8, ph = H - B - 8;
  const maxHz = 6000;
  if (S.view === 'spectrum' && sp) {
    grid(ctx, W, H, L, B, pw, ph, maxHz, [-100, 0], 'dBFS');
    const plot = (arr, color) => {
      ctx.strokeStyle = color; ctx.lineWidth = 1.5; ctx.beginPath();
      arr.forEach((v, i) => { const f = i * sp.bin_hz; if (f > maxHz) return;
        const x = L + f / maxHz * pw, y = 8 + (Math.min(0, Math.max(-100, v)) / -100) * ph;
        i ? ctx.lineTo(x, y) : ctx.moveTo(x, y); });
      ctx.stroke();
    };
    plot(sp.input_dbfs, '#f0a64a'); plot(sp.output_dbfs, '#4fc3b0');
    legend.replaceChildren(el('span', {}, el('span', { class: 'key', style: 'border-color:#f0a64a' }), 'Core input'),
      el('span', {}, el('span', { class: 'key', style: 'border-color:#4fc3b0' }), 'CH1 OUT'),
      el('span', {}, `Spectrum dBFS (full-scale sine = 0 dBFS) · ${sp.fft_n} pt ${sp.window} · ${sp.bin_hz.toFixed(2)} Hz/bin · ${sp.tap}`));
  } else if (S.view === 'waterfall') {
    const rows = S.waterfall; const n = rows.length;
    const img = ctx.createImageData(Math.max(1, Math.floor(pw)), Math.max(1, Math.floor(ph)));
    for (let y = 0; y < img.height; y++) {
      const row = rows[n - 1 - Math.floor(y / img.height * 120)];
      for (let x = 0; x < img.width; x++) {
        const k = (y * img.width + x) * 4; let v = -120;
        if (row) { const idx = Math.floor(x / img.width * maxHz / (44100 / 1024)); v = row[idx] ?? -120; }
        const a = Math.max(0, Math.min(1, (v + 100) / 90));
        img.data[k] = 15 + a * 225; img.data[k + 1] = 20 + a * 150; img.data[k + 2] = 25 + a * 50; img.data[k + 3] = 255;
      }
    }
    ctx.putImageData(img, L * dpr, 8 * dpr);
    axisX(ctx, L, B, pw, ph, H, maxHz);
    legend.replaceChildren(el('span', {}, 'CH1 OUT, newest at the top, 12 s at 10 Hz · colour −100 … −10 dBFS'));
  } else if (S.view === 'time') {
    const h = S.history; const span = 60;
    grid(ctx, W, H, L, B, pw, ph, null, [-60, 40], 'dB');
    const now = h.length ? h[h.length - 1].t : 0;
    const line = (key, color) => { ctx.strokeStyle = color; ctx.lineWidth = 1.5; ctx.beginPath(); let first = true;
      for (const p of h) { const v = p[key]; if (v === null || v === undefined) { first = true; continue; }
        const x = L + (1 - (now - p.t) / span) * pw, y = 8 + (40 - Math.max(-60, Math.min(40, v))) / 100 * ph;
        first ? ctx.moveTo(x, y) : ctx.lineTo(x, y); first = false; }
      ctx.stroke(); };
    line('snr', '#e6edf3'); line('inp', '#f0a64a'); line('out', '#4fc3b0');
    legend.replaceChildren(el('span', {}, el('span', { class: 'key', style: 'border-color:#e6edf3' }), 'measured SNR (cumulative) dB'),
      el('span', {}, el('span', { class: 'key', style: 'border-color:#f0a64a' }), 'input RMS dBFS'),
      el('span', {}, el('span', { class: 'key', style: 'border-color:#4fc3b0' }), 'output RMS dBFS'), el('span', {}, 'last 60 s'));
  }
}
function grid(ctx, W, H, L = 44, B = 22, pw = W - 52, ph = H - 30, maxHz = 6000, yr = [-100, 0], unit = '') {
  ctx.strokeStyle = '#1e262f'; ctx.fillStyle = '#9aa7b4'; ctx.font = '11px system-ui'; ctx.lineWidth = 1;
  const steps = 5;
  for (let i = 0; i <= steps; i++) { const y = 8 + i / steps * ph; ctx.beginPath(); ctx.moveTo(L, y); ctx.lineTo(L + pw, y); ctx.stroke();
    ctx.fillText(String(Math.round(yr[1] - i / steps * (yr[1] - yr[0]))), 4, y + 4); }
  ctx.fillText(unit, L + 4, 20);
  if (maxHz) axisX(ctx, L, B, pw, ph, H, maxHz);
}
function axisX(ctx, L, B, pw, ph, H, maxHz) {
  ctx.fillStyle = '#9aa7b4'; ctx.strokeStyle = '#1e262f';
  for (let f = 0; f <= maxHz; f += 1000) { const x = L + f / maxHz * pw; ctx.beginPath(); ctx.moveTo(x, 8); ctx.lineTo(x, 8 + ph); ctx.stroke();
    ctx.fillText(f / 1000 + ' kHz', Math.min(x - 12, L + pw - 34), H - 6); }
}

/* ------------------------------------------------------------------ telemetry */
function onSnapshot(s) {
  const wasRunning = running();
  S.snap = s;
  if (s.configs) { S.configs = s.configs; }
  if (running()) {
    const tel = s.telemetry; const r = tel.routes[Math.min(S.route, tel.routes.length - 1)];
    const inDb = tel.input_rms_dbfs.filter((v) => v !== null);
    S.history.push({ t: performance.now() / 1000, snr: r.snr_measured_db, inp: inDb.length ? Math.max(...inDb) : null, out: tel.output_rms_dbfs[0] });
    while (S.history.length > 700) S.history.shift();
    if (s.spectrum) { S.waterfall.push(s.spectrum.output_dbfs); while (S.waterfall.length > 120) S.waterfall.shift(); }
  }
  renderHeader(); renderIO(); renderMeters(); renderMetrics();
  if (wasRunning !== running()) { renderFlow(); renderChannel(); }
  drawPlot();
}
function connect() {
  const ws = new WebSocket((location.protocol === 'https:' ? 'wss://' : 'ws://') + location.host + API + '/telemetry');
  ws.onmessage = (ev) => onSnapshot(JSON.parse(ev.data));
  ws.onclose = () => setTimeout(connect, 1500);
}

/* ------------------------------------------------------------------ actions */
async function startStop() {
  try {
    if (running()) { onSnapshot(await api('POST', '/stop')); toast(t('stopped_t', 'Stopped.')); return; }
    const s = await api('POST', '/start', { input_device: S.inDev, output_device: S.outDev, rate: S.rate,
      block_size: S.block, routing: S.routing, allow_resample: S.allowRs });
    showError(''); onSnapshot(s);
    toast(s.muted ? t('started_muted', 'Running – output is muted. Unmute when the routing is safe.') : t('started', 'Running.'));
  } catch (e) {
    showError((e.status === 409 && e.code === 'resample_not_allowed' ? '' : '') + e.message);
  }
}
async function loadRate() { S.rateCheck = await api('GET', '/rates?rate=' + S.rate); renderIO(); loadFlow(); }

function wire() {
  document.querySelectorAll('[data-lang]').forEach((b) => b.addEventListener('click', () => {
    S.lang = b.dataset.lang; localStorage.setItem('ionos.lang', S.lang); applyLang(); }));
  $('run-btn').addEventListener('click', startStop);
  $('in-dev').addEventListener('change', (e) => { S.inDev = e.target.value; if (S.inDev === 'simulated') { S.outDev = 'simulated'; $('out-dev').value = 'simulated'; } devHint(); });
  $('out-dev').addEventListener('change', (e) => { S.outDev = e.target.value; if (S.outDev === 'simulated') { S.inDev = 'simulated'; $('in-dev').value = 'simulated'; } devHint(); });
  $('rate').addEventListener('change', (e) => { S.rate = Number(e.target.value); S.allowRs = false; loadRate(); });
  $('allow-rs').addEventListener('change', (e) => { S.allowRs = e.target.checked; renderIO(); });
  $('routing').addEventListener('change', (e) => { S.routing = e.target.value; if (S.routing !== 'duplex') S.route = 0; renderAll(); loadFlow(); });
  $('block').addEventListener('change', (e) => { S.block = Number(e.target.value); });
  $('mute-btn').addEventListener('click', async () => { const m = !(S.snap ? S.snap.muted : true); await api('POST', '/mute', { muted: m }); S.snap = { ...(S.snap || {}), muted: m }; renderIO(); });
  $('tone-btn').addEventListener('click', async () => { S.toneOn = !S.toneOn; await api('POST', '/tone', { hz: S.toneOn ? 1500 : null }); renderIO();
    toast(S.toneOn ? t('tone_on', 'Test tone 1500 Hz at −12.7 dBFS RMS replaces the input (left / CH1, right silent).') : t('tone_off', 'Test tone off.')); });
  const snrSet = (v) => { const c = cfg(); let x = Number(v); if (Number.isNaN(x)) return; x = Math.max(-40, Math.min(40, compat() ? Math.round(x) : Math.round(x * 2) / 2)); if (x !== c.snr_db) putConfig({ snr_db: x }); };
  $('snr-num').addEventListener('change', (e) => snrSet(e.target.value));
  $('snr-range').addEventListener('input', (e) => { $('snr-num').value = e.target.value; });
  $('snr-range').addEventListener('change', (e) => snrSet(e.target.value));
  const num = (id, key, intOnly) => $(id).addEventListener('change', (e) => { const v = Number(e.target.value); if (!Number.isNaN(v)) putConfig({ [key]: intOnly && compat() ? Math.round(v) : v }); });
  num('fade-depth', 'fade_depth_db', true); num('offset', 'offset_hz', true); num('seed', 'seed', true);
  num('fade-rate-num', 'fade_rate_hz'); num('fm-dev-num', 'fm_deviation_hz'); num('fm-rate-num', 'fm_rate_hz');
  for (const [id, key] of [['fade-rate', 'fade_rate_hz'], ['fm-dev', 'fm_deviation_hz'], ['fm-rate', 'fm_rate_hz']])
    $(id).addEventListener('change', (e) => putConfig({ [key]: Number(e.target.value) }));
  $('in-gain').addEventListener('change', (e) => putConfig({ ch1_in_level: Number(e.target.value), ch2_in_level: Number(e.target.value) }));
  $('out-gain').addEventListener('change', (e) => putConfig({ ch1_out_level: Number(e.target.value), ch2_out_level: Number(e.target.value) }));
  $('noise-en').addEventListener('change', (e) => putConfig({ noise_enabled: e.target.checked }));
  $('snr-ref').addEventListener('change', (e) => putConfig({ snr_reference: e.target.value, signal_rms_dbfs: null, signal_peak_dbfs: null }));
  $('sig-peak').addEventListener('change', (e) => putConfig({ signal_peak_dbfs: e.target.value === '' ? null : Number(e.target.value) }));
  $('sig-rms').addEventListener('change', (e) => putConfig({ signal_rms_dbfs: e.target.value === '' ? null : Number(e.target.value) }));
  $('reset-btn').addEventListener('click', async () => { try { onSnapshot(await api('POST', '/reset')); toast('Engines restarted.'); } catch (e) { showError(e.message); } });
  $('adv-toggle').addEventListener('click', () => { const open = $('adv').hidden; $('adv').hidden = !open; $('adv-toggle').setAttribute('aria-expanded', String(open)); $('adv-arrow').textContent = open ? '▾' : '▸'; });
  window.addEventListener('resize', drawPlot);
}
function devHint() {
  const d = S.devices.find((x) => x.id === S.inDev) || {};
  const note = $('devices-note');
  if (S.devicesInfo && !S.devicesInfo.available) { note.hidden = false; note.textContent = S.devicesInfo.error + ' – only the simulated device is available.'; }
  else if (d.default_samplerate && d.id !== 'simulated') { note.hidden = false; note.textContent = `Device default rate: ${d.default_samplerate} Hz. Set the same rate below, or change the device to 44100 Hz in the OS.`; }
  else note.hidden = true;
}

function renderAll() { renderChannel(); renderAdvanced(); renderIO(); renderHeader(); renderMetrics(); renderMeters(); renderViews(); renderFlow(); drawPlot(); }

async function init() {
  wire();
  try {
    const [ver, opts, chans, devs, c0, c1, st] = await Promise.all([api('GET', '/version'), api('GET', '/options'), api('GET', '/channels'),
      api('GET', '/devices'), api('GET', '/config?route=0'), api('GET', '/config?route=1'), api('GET', '/status')]);
    $('version').textContent = `v${ver.version} · HF channel simulator`;
    S.opts = opts; S.channels = chans; S.devicesInfo = devs; S.devices = devs.devices;
    S.configs = [c0.config, c1.config]; S.generation = c0.generation;
    const devOpts = (kind) => S.devices.filter((d) => d.id === 'simulated' || d[kind] > 0)
      .map((d) => [d.id, d.id === 'simulated' ? d.name : `${d.name} · ${d.hostapi} · ${d[kind]} ch`]);
    fillSelect($('in-dev'), devOpts('max_input_channels'), S.inDev);
    fillSelect($('out-dev'), devOpts('max_output_channels'), S.outDev);
    fillSelect($('rate'), opts.device_rates.map((r) => [r, r + ' Hz']), S.rate);
    fillSelect($('block'), opts.block_sizes.map((b) => [b, String(b)]), S.block);
    if (st.state === 'running') { const p = st.params; Object.assign(S, { rate: p.rate, allowRs: p.allow_resample, routing: p.routing, block: p.block_size, inDev: p.input_device, outDev: p.output_device }); }
    $('routing').value = S.routing; $('rate').value = S.rate; $('block').value = S.block;
    devHint(); S.snap = st; await loadRate();
    applyLang(); connect();
  } catch (e) { showError('Cannot reach the local API: ' + e.message); }
}
document.addEventListener('DOMContentLoaded', init);
