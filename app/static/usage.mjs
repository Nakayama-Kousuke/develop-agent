/* Top bar meters: Claude and GPT subscription usage, and CPU, GPU, and storage of this machine. */

const $ = (selector) => document.querySelector(selector);
const usageIntervalMs = 30000;
const resourceIntervalMs = 5000;
const gib = 1024 ** 3;
const state = { usage: null, refreshing: false, toast: () => {} };

function element(tag, className = '', text = '') {
  /** Create an element with an optional class and text; return it. */
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text) node.textContent = text;
  return node;
}

function level(percent, warn, high) {
  /** Return the color level (ok, warn, or high) of a percent against two thresholds. */
  return percent >= high ? 'high' : percent >= warn ? 'warn' : 'ok';
}

function formatRemaining(epochSeconds) {
  /** Format the time until an epoch-seconds moment as a short Japanese phrase, or null when it has passed. */
  const seconds = epochSeconds - Date.now() / 1000;
  if (seconds <= 0) return null;
  const minutes = Math.round(seconds / 60);
  if (minutes < 60) return `${minutes}分`;
  const hours = Math.floor(minutes / 60);
  if (hours < 48) return `${hours}時間${minutes % 60}分`;
  return `${Math.floor(hours / 24)}日${hours % 24}時間`;
}

function formatAgo(iso) {
  /** Format how long ago an ISO timestamp was; return text. */
  const minutes = Math.max(0, Math.round((Date.now() - new Date(iso).getTime()) / 60000));
  return minutes < 1 ? 'たった今' : minutes < 60 ? `${minutes}分前` : minutes < 2880 ? `${Math.round(minutes / 60)}時間前` : `${Math.round(minutes / 1440)}日前`;
}

function meter(label, percent, valueText, title, thresholds = [70, 90], dim = false) {
  /** Build one labeled bar with a value text and a hover title; return it. */
  const wrapper = element('span', `u-meter ${dim ? 'dim' : level(percent, ...thresholds)}`);
  wrapper.title = title;
  const bar = element('span', 'u-bar');
  const fill = element('span', 'u-fill');
  fill.style.width = `${Math.min(100, Math.max(0, percent))}%`;
  bar.append(fill);
  wrapper.append(element('i', 'u-label', label), bar, element('em', '', valueText));
  return wrapper;
}

function windowMeter(win, observedAt) {
  /** Build the meter of one subscription window (5 hours or a week) with its reset time in the hover title. */
  const remaining = formatRemaining(win.resets_at);
  const reset = win.resets_at ? new Date(win.resets_at * 1000).toLocaleString('ja-JP', { month: 'numeric', day: 'numeric', hour: '2-digit', minute: '2-digit' }) : '不明';
  const title = win.expired
    ? `${win.label}枠: リセット済み（取得した値は ${win.used_percent}%。次に使うまで更新されません）\n取得: ${formatAgo(observedAt)}`
    : `${win.label}枠: ${win.used_percent}% 使用\nリセットまで ${remaining}（${reset}）\n取得: ${formatAgo(observedAt)}`;
  return meter(win.label, win.expired ? 0 : win.used_percent, win.expired ? 'リセット済' : `${Math.round(win.used_percent)}%`, title, [60, 85], win.expired);
}

function providerGroup(name, reading, missingText, extra) {
  /** Build one provider's group: name, plan, window meters, and age (or a missing-data note); return it. */
  const group = element('span', 'u-group');
  group.append(element('b', 'u-name', name));
  if (!reading) {
    group.append(element('small', 'u-missing', missingText));
  } else {
    if (reading.plan) group.append(element('small', 'u-plan', reading.plan));
    for (const win of reading.windows) group.append(windowMeter(win, reading.observed_at));
    const age = element('small', 'u-age', formatAgo(reading.observed_at));
    age.title = `取得: ${new Date(reading.observed_at).toLocaleString('ja-JP')}`;
    group.append(age);
  }
  if (extra) group.append(extra);
  return group;
}

function renderUsage() {
  /** Render the Claude and GPT subscription meters from the loaded usage; return nothing. */
  if (!state.usage) return;
  const refresh = element('button', 'u-refresh', state.refreshing ? '更新中…' : '↻');
  refresh.type = 'button';
  refresh.disabled = state.refreshing;
  refresh.title = 'Claude の使用量を更新します（Haiku を 1 回呼ぶため、ごくわずかに使用量を消費します）';
  refresh.addEventListener('click', refreshClaude);
  $('#usage-subscriptions').replaceChildren(
    providerGroup('Claude', state.usage.claude, '未取得（↻ で取得）', refresh),
    providerGroup('GPT', state.usage.codex, '記録なし'),
  );
}

function renderResources(data) {
  /** Render the CPU, GPU, and storage meters from a resources reading; return nothing. */
  const row = $('#usage-resources');
  const cpu = element('span', 'u-group');
  cpu.append(meter('CPU', data.cpu.percent, `${Math.round(data.cpu.percent)}%`, `CPU ${data.cpu.percent}%（${data.cpu.cores} コア、負荷平均 ${data.cpu.load1}）`));
  const groups = [cpu];
  for (const gpu of data.gpu) {
    const memory = (100 * gpu.memory_used_mb) / gpu.memory_total_mb;
    const group = element('span', 'u-group');
    group.append(
      meter('GPU', gpu.percent, `${Math.round(gpu.percent)}%`, `${gpu.name}\n使用率 ${gpu.percent}%・温度 ${gpu.temperature}℃`),
      meter('VRAM', memory, `${(gpu.memory_used_mb / 1024).toFixed(1)}/${(gpu.memory_total_mb / 1024).toFixed(0)} GB`, `${gpu.name}\nVRAM ${gpu.memory_used_mb} / ${gpu.memory_total_mb} MiB（${memory.toFixed(0)}%）`, [80, 92]),
    );
    groups.push(group);
  }
  for (const disk of data.storage) {
    const group = element('span', 'u-group');
    group.append(meter(data.storage.length > 1 ? disk.mount : 'ディスク', disk.percent, `${Math.round(disk.used / gib)}/${Math.round(disk.total / gib)} GB`, `${disk.mount}\n使用 ${(disk.used / gib).toFixed(1)} GB / 全体 ${(disk.total / gib).toFixed(1)} GB（${disk.percent}%）\n空き ${((disk.total - disk.used) / gib).toFixed(1)} GB`, [80, 90]));
    groups.push(group);
  }
  row.replaceChildren(...groups);
}

async function fetchJson(path, options) {
  /** Fetch path and return its JSON body; throw the server's error text on failure. */
  const response = await fetch(path, options);
  const body = await response.json();
  if (!response.ok) throw new Error(body.error || `${response.status}`);
  return body;
}

async function loadUsage() {
  /** Reload subscription usage and render it; return nothing. */
  try { state.usage = await fetchJson('/api/usage'); renderUsage(); } catch { /* The bar keeps its last values. */ }
}

async function loadResources() {
  /** Reload machine resources and render them unless the page is hidden; return nothing. */
  if (document.hidden) return;
  try { renderResources(await fetchJson('/api/resources')); } catch { /* The bar keeps its last values. */ }
}

async function refreshClaude() {
  /** Ask the server to read Claude's usage with a minimal call, then render the result; return nothing. */
  state.refreshing = true;
  renderUsage();
  try {
    state.usage = { ...state.usage, claude: await fetchJson('/api/usage/claude/refresh', { method: 'POST', body: '{}' }) };
  } catch (error) { state.toast(`Claude の使用量を取得できませんでした: ${error.message}`); }
  state.refreshing = false;
  renderUsage();
}

export function initUsage({ toast }) {
  /** Start the periodic usage and resource updates; toast shows errors; return nothing. */
  state.toast = toast;
  loadUsage();
  loadResources();
  setInterval(loadUsage, usageIntervalMs);
  setInterval(loadResources, resourceIntervalMs);
  window.addEventListener('agent-run-finished', loadUsage);
  document.addEventListener('visibilitychange', () => { if (!document.hidden) { loadUsage(); loadResources(); } });
}
