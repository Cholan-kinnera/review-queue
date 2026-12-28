'use strict';
const $ = (s, el = document) => el.querySelector(s), $$ = (s, el = document) => [...el.querySelectorAll(s)];
const root = document.documentElement, data = JSON.parse($('#data').textContent), gh = `https://github.com/${data.repo}`;
// Text from GitHub only ever goes through textContent.
const make = (tag, props = {}, ...kids) => { const el = Object.assign(document.createElement(tag), props); el.append(...kids); return el; };
const svg = (tag, attrs = {}, text = '') => { const el = document.createElementNS('http://www.w3.org/2000/svg', tag); for (const k in attrs) el.setAttribute(k, attrs[k]); el.textContent = text; return el; };
const icon = from => $(from + ' .i').cloneNode(true);

// ---------- settings ----------
const defaults = { theme: 'system', density: 'comfortable', motion: 'system', start: 'overview', live: true, people: true };
let settings = { ...defaults };
try { settings = { ...defaults, ...JSON.parse(localStorage.getItem('review-queue') || '{}') }; } catch {}
const save = () => { try { localStorage.setItem('review-queue', JSON.stringify(settings)); } catch {} };
const lessMotion = matchMedia('(prefers-reduced-motion: reduce)');
const calm = () => settings.motion === 'reduced' || (settings.motion !== 'full' && lessMotion.matches);
function apply() {
  root.dataset.theme = settings.theme; root.dataset.density = settings.density; root.dataset.motion = settings.motion;
  root.classList.toggle('calm', calm());
  for (const k of ['theme', 'density', 'motion']) for (const r of $$(`#settings [name=${k}]`)) r.checked = r.value === settings[k];
  $('#settings [name=start]').value = settings.start; $('#people').checked = settings.people;
}
lessMotion.addEventListener('change', apply);
function change(fn) { if (calm() || !document.startViewTransition) { fn(); return null; } return document.startViewTransition(fn); }
$('#gear').onclick = () => $('#settings').showModal();
$('#settings').addEventListener('change', e => {
  const { name, value } = e.target; settings[name] = value; save();
  if (name !== 'theme') { apply(); layout(); return; }
  const card = e.target.closest('label').getBoundingClientRect(), x = card.x + card.width / 2, y = card.y + card.height / 2;
  root.classList.add('reveal');
  const t = change(apply);
  if (!t) { root.classList.remove('reveal'); return; }
  t.ready.then(() => root.animate({ clipPath: [`circle(0 at ${x}px ${y}px)`, `circle(${Math.hypot(innerWidth, innerHeight)}px at ${x}px ${y}px)`] },
    { duration: 520, easing: 'cubic-bezier(.4,0,.2,1)', pseudoElement: '::view-transition-new(root)' })).catch(() => {});
  t.finished.finally(() => root.classList.remove('reveal'));
});
$('#reset').onclick = () => { settings = { ...defaults }; save(); apply(); live(); };
for (const d of $$('dialog')) d.addEventListener('click', e => { if (e.target === d) d.close(); });

// ---------- views ----------
const views = $$('main > section'), tabs = $$('nav a'), none = $('.none');
let current = null;
function ink() { const a = $('nav [aria-current]'); $('.ink').style.transform = `translateX(${a.offsetLeft}px) scaleX(${a.offsetWidth})`; }
function show(id) {
  current = id;
  for (const v of views) v.hidden = v.id !== id;
  for (const a of tabs) a.hash === '#' + id ? a.setAttribute('aria-current', 'page') : a.removeAttribute('aria-current');
  const tab = $('nav [aria-current]');
  tab.parentNode.scrollTo({ left: tab.offsetLeft - 80, behavior: calm() ? 'auto' : 'smooth' });
  ink(); filter(); if (id === 'overview') { layout(); draw(); }
}
function route(first) {
  const target = location.hash.length > 1 ? document.getElementById(location.hash.slice(1)) : null;
  const view = target && target.closest('main > section');
  if (!view && !first) return;
  const id = view ? view.id : settings.start;
  const go = () => { show(id); target && target !== view ? target.scrollIntoView() : first || scrollTo(0, 0); };
  if (first || id === current) return go();
  root.style.setProperty('--dir', views.findIndex(v => v.id === id) > views.findIndex(v => v.id === current) ? 1 : -1);
  change(go);
}
addEventListener('hashchange', () => route(false));

// ---------- lists ----------
const lanes = $$('[role=tab]');
function pick(tab, focus) {
  for (const t of lanes) { const on = t === tab; t.setAttribute('aria-selected', on); t.tabIndex = on ? 0 : -1; document.getElementById(t.getAttribute('aria-controls')).hidden = !on; }
  if (focus) tab.focus(); filter();
}
const step = (e, items, act) => { const by = { ArrowRight: 1, ArrowDown: 1, ArrowLeft: -1, ArrowUp: -1 }[e.key]; if (!by) return; e.preventDefault(); act(items[(items.indexOf(e.currentTarget) + by + items.length) % items.length]); };
for (const t of lanes) { t.onclick = () => change(() => pick(t)); t.onkeydown = e => step(e, lanes, n => pick(n, true)); t.tabIndex = t === lanes[0] ? 0 : -1; $('b', t).dataset.all = $('b', t).textContent; }
function filter() {
  const view = document.getElementById(current), box = $('.filter', view), text = box ? box.value.trim().toLowerCase() : '', items = $$('[data-text]', view);
  for (const el of items) el.hidden = !el.dataset.text.includes(text) || ($('#unverified').checked && el.dataset.verified === 'true');
  if (current === 'review') for (const t of lanes) $('b', t).textContent = text ? $$(`#${t.getAttribute('aria-controls')} [data-text]:not([hidden])`).length : $('b', t).dataset.all;
  const visible = items.filter(el => !el.hidden && !el.closest('[role=tabpanel][hidden]'));
  none.hidden = !text || visible.length > 0;
}
for (const f of $$('.filter')) f.addEventListener('input', filter);
$('#unverified').addEventListener('change', filter);

// ---------- tooltip ----------
const tip = $('#tip');
function hint(x, y, ...kids) {
  tip.replaceChildren(...kids); tip.hidden = false;
  const w = tip.offsetWidth, h = tip.offsetHeight;
  tip.style.transform = `translate(${Math.max(8, Math.min(x + 14, innerWidth - w - 8))}px,${y + h + 24 > innerHeight ? y - h - 12 : y + 16}px)`;
}
const unhint = () => { tip.hidden = true; };
const plural = (n, word) => `${n} ${word}${n === 1 ? '' : 's'}`;

// ---------- dots: one per open pull request ----------
const field = $('#dots'), days = p => Math.floor((new Date(data.updated) - new Date(p.created)) / 864e5);
const bin = (value, edges) => edges.findIndex(e => value <= e);
const groupings = {
  lane: [['Ready for a maintainer', 'Waiting on the author', 'Draft or on hold', 'From bots'], p => ['maintainer', 'author', 'blocked', 'bots'].indexOf(p.lane)],
  approvals: [['No approvals', '1 approval', '2 approvals', '3 approvals'], p => p.approvals],
  age: [['Up to 2 days', '3 to 7 days', '8 to 14 days', 'Over 14 days'], p => bin(days(p), [2, 7, 14, Infinity])],
  size: [['Up to 50 lines', '51 to 250 lines', '251 to 1000 lines', 'Over 1000 lines'], p => bin(p.lines, [50, 250, 1000, Infinity])],
};
const who = { maintainer: 'Waiting on a maintainer', author: 'Waiting on the author', blocked: 'Draft or on hold', bots: 'From a bot' };
let grouping = 'lane', placed = false;
const caps = [0, 1, 2, 3].map(() => field.appendChild(make('div', { className: 'cap' })));
const dots = data.prs.map((p, i) => {
  const el = make('a', { className: `dot ${p.lane}`, href: `${gh}/pull/${p.n}`, tabIndex: i ? -1 : 0 });
  el.setAttribute('aria-label', `#${p.n} ${p.title}. ${who[p.lane]}`);
  const info = () => { const r = el.getBoundingClientRect(); hint(r.x + 12, r.y + 12, make('strong', { textContent: p.title }), make('span', { textContent: `#${p.n} by ${p.author}` }), make('span', { textContent: `${who[p.lane]}. ${plural(p.approvals, 'approval')}, ${plural(p.lines, 'line')}, open ${plural(days(p), 'day')}.` })); };
  el.onpointerenter = info; el.onfocus = info; el.onpointerleave = el.onblur = unhint;
  el.onkeydown = e => step(e, order, n => { for (const d of dots) d.el.tabIndex = -1; n.tabIndex = 0; n.focus(); });
  field.append(el); return { p, el };
});
let order = dots.map(d => d.el);
function layout() {
  const width = field.clientWidth; if (!width) return;
  const [names, key] = groupings[grouping], groups = names.map(() => []);
  for (const d of dots) groups[key(d.p)].push(d);
  const narrow = width < 640, pad = 16, gap = 36, label = 150; let size = narrow ? 28 : 38, rows = 4, x = pad, y = 8;
  const cols = g => Math.ceil(g.length / rows), wide = g => Math.max(cols(g) * size, label);
  if (!narrow) while (rows < 40 && groups.reduce((n, g) => n + wide(g) + gap, 2 * pad - gap) > width) size > 28 ? size-- : rows++;
  field.style.setProperty('--d', `${size - 2}px`);
  const across = Math.floor((width - 2 * pad) / size); order = [];
  groups.forEach((g, i) => {
    caps[i].replaceChildren(make('b', { textContent: g.length }), names[i]);
    caps[i].style.transform = `translate(${x}px,${y}px)`;
    g.forEach((d, n) => {
      const cx = narrow ? n % across : Math.floor(n / rows), cy = narrow ? Math.floor(n / across) : n % rows;
      d.el.style.transitionDelay = placed && !calm() ? `${n * 5}ms` : '0ms';
      d.el.style.transform = `translate(${x + cx * size}px,${y + 56 + cy * size}px)`; order.push(d.el);
    });
    if (narrow) y += 70 + Math.ceil(g.length / across) * size; else x += wide(g) + gap;
  });
  field.style.height = `${narrow ? y + 8 : 56 + rows * size + 24}px`;
  if (!placed) { placed = true; if (!calm()) dots.forEach((d, i) => d.el.animate([{ transform: `translate(${-60 - (i % 9) * 20}px,${60 + (i * 37) % 90}px)` }, { transform: d.el.style.transform }], { duration: 900, delay: i * 7, easing: 'cubic-bezier(.2,.8,.2,1)', fill: 'backwards' })); }
}
const groupButtons = $$('[data-group]');
function regroup(b, focus) { grouping = b.dataset.group; for (const o of groupButtons) { o.setAttribute('aria-checked', o === b); o.tabIndex = o === b ? 0 : -1; } if (focus) b.focus(); unhint(); layout(); }
for (const b of groupButtons) { b.onclick = () => regroup(b); b.onkeydown = e => step(e, groupButtons, n => regroup(n, true)); b.tabIndex = grouping === b.dataset.group ? 0 : -1; }

// ---------- daily chart ----------
const chart = $('#chart'), series = [['opened', 'Opened', 'opened'], ['merged', 'Merged', 'merges']];
const dayName = d => new Date(d + 'T00:00Z').toLocaleDateString('en-GB', { day: 'numeric', month: 'short', timeZone: 'UTC' });
let drawn = false;
function draw() {
  const rows = data.daily, W = chart.clientWidth - 32, H = 240; if (W < 50) return;
  if (!rows.length) { chart.replaceChildren(make('p', { className: 'empty', textContent: 'No daily counts in this build.' })); return; }
  const top = Math.max(10, Math.ceil(Math.max(...rows.flatMap(r => [r.opened, r.merged])) / 10) * 10), right = 62, left = 30, bottom = 214;
  const X = i => left + i * (W - left - right) / Math.max(1, rows.length - 1), Y = v => bottom - v / top * (bottom - 12);
  const el = svg('svg', { viewBox: `0 0 ${W} ${H}`, role: 'img', 'aria-label': `Pull requests opened and merged each day, ${dayName(rows[0].day)} to ${dayName(rows.at(-1).day)}. The table below has every value.` });
  for (const v of [0, top / 2, top]) el.append(svg('line', { class: 'grid', x1: left, x2: W - right, y1: Y(v), y2: Y(v) }), svg('text', { x: left - 8, y: Y(v) + 4, 'text-anchor': 'end' }, v));
  const every = Math.ceil(rows.length / Math.max(2, Math.floor(W / 110)));
  rows.forEach((r, i) => { if (i % every === 0) el.append(svg('text', { x: X(i), y: H - 6, 'text-anchor': 'middle' }, dayName(r.day))); });
  const ends = series.map(([k]) => Y(rows.at(-1)[k])); if (Math.abs(ends[0] - ends[1]) < 16) { const mid = (ends[0] + ends[1]) / 2, up = ends[0] <= ends[1] ? -8 : 8; ends[0] = mid + up; ends[1] = mid - up; }
  series.forEach(([k, name, cls], s) => {
    const line = svg('path', { class: `ln ${cls}`, d: rows.map((r, i) => `${i ? 'L' : 'M'}${X(i).toFixed(1)} ${Y(r[k]).toFixed(1)}`).join(''), pathLength: 1 });
    el.append(line, svg('circle', { class: `pt ${cls}`, r: 5, cx: X(rows.length - 1), cy: Y(rows.at(-1)[k]) }), svg('text', { class: 'name', x: W - right + 10, y: ends[s] + 4 }, name));
    if (!drawn && !calm()) line.animate([{ strokeDasharray: 1, strokeDashoffset: 1 }, { strokeDasharray: 1, strokeDashoffset: 0 }], { duration: 1100, easing: 'ease-out' });
  });
  const cross = svg('line', { class: 'cross', y1: 12, y2: bottom, visibility: 'hidden' }); el.append(cross);
  chart.replaceChildren(el); chart.tabIndex = 0; chart.setAttribute('role', 'group'); chart.setAttribute('aria-label', 'Daily chart. Use the arrow keys to read each day.'); drawn = true;
  let at = rows.length - 1;
  const read = i => { at = Math.max(0, Math.min(rows.length - 1, i)); const r = el.getBoundingClientRect(); cross.setAttribute('x1', X(at)); cross.setAttribute('x2', X(at)); cross.setAttribute('visibility', 'visible'); hint(r.x + X(at) * r.width / W, r.y + 50, make('strong', { textContent: dayName(rows[at].day) }), ...series.map(([k, name, cls]) => make('span', { className: `key ${cls}`, textContent: `${rows[at][k]} ${name.toLowerCase()}` }))); };
  chart.onpointermove = e => { const r = el.getBoundingClientRect(); read(Math.round(((e.clientX - r.x) * W / r.width - left) / (W - left - right) * (rows.length - 1))); };
  chart.onfocus = () => { if (chart.matches(':focus-visible')) read(at); };
  chart.onkeydown = e => { const by = { ArrowLeft: -1, ArrowRight: 1 }[e.key]; if (by) { e.preventDefault(); read(at + by); } };
  chart.onpointerleave = chart.onblur = () => { cross.setAttribute('visibility', 'hidden'); unhint(); };
}
$('#table').append(make('table', {}, make('thead', {}, make('tr', {}, ...['Day', 'Opened', 'Merged'].map(t => make('th', { scope: 'col', textContent: t })))), make('tbody', {}, ...data.daily.map(r => make('tr', {}, make('th', { scope: 'row', textContent: dayName(r.day) }), make('td', { textContent: r.opened }), make('td', { textContent: r.merged }))))));
new ResizeObserver(() => { if (current === 'overview') { layout(); draw(); } ink(); }).observe($('main'));

// ---------- live activity ----------
const feed = $('#feed'), note = $('#feednote'), EVERY = 120000, seen = new Map();
let etag = '', timer = 0, polled = false;
const ago = t => { const m = Math.max(0, Math.round((Date.now() - new Date(t)) / 6e4)); return m < 1 ? 'now' : m < 60 ? `${m} min` : m < 1440 ? `${Math.round(m / 60)} h` : `${Math.round(m / 1440)} d`; };
function describe(e) {
  const p = e.payload || {}, pull = p.pull_request, issue = p.issue, n = p.number || (pull && pull.number) || (issue && issue.number);
  const verbs = { opened: 'opened', closed: pull && pull.merged ? 'merged' : 'closed', merged: 'merged', reopened: 'reopened', labeled: 'labelled', unlabeled: 'removed a label from', assigned: 'assigned', ready_for_review: 'marked ready' };
  const isPull = pull || (issue && issue.pull_request);
  if (e.type === 'PushEvent') return { icon: '[href="#overview"]', text: `pushed to ${String(p.ref || '').replace('refs/heads/', '')}` };
  if (!n) return null;
  const text = { IssueCommentEvent: 'commented on', PullRequestReviewEvent: 'reviewed', PullRequestReviewCommentEvent: 'commented on the code of', PullRequestEvent: verbs[p.action], IssuesEvent: verbs[p.action] }[e.type];
  return text ? { n, text, icon: isPull ? '[href="#review"]' : '[href="#issues"]', url: `${gh}/${isPull ? 'pull' : 'issues'}/${Number(n)}` } : null;
}
function paint(fresh = new Set()) {
  const list = [...seen.values()].filter(e => !settings.people || !/\[bot\]$/.test(e.actor.login)).sort((a, b) => b.created_at.localeCompare(a.created_at)).slice(0, 40);
  const items = [];
  for (const e of list) {
    const d = describe(e); if (!d) continue;
    const li = make('li', {}, icon(`nav ${d.icon}`), make('div', {}, make('strong', { textContent: e.actor.login }), ` ${d.text} `, d.url ? make('a', { href: d.url, textContent: `#${d.n}` }) : ''), make('time', { dateTime: e.created_at, textContent: ago(e.created_at) }));
    items.push(li);
    if (fresh.has(e.id)) { if (!calm()) requestAnimationFrame(() => li.animate([{ opacity: 0, transform: 'translateY(-12px)' }, { opacity: 1, transform: 'none' }], { duration: 400, easing: 'cubic-bezier(.2,.8,.2,1)' })); const dot = dots.find(x => x.p.n === d.n); if (dot) { dot.el.classList.remove('hit'); void dot.el.offsetWidth; dot.el.classList.add('hit'); } }
  }
  feed.replaceChildren(...items);
  if (!items.length && polled) feed.append(make('li', { textContent: 'No activity from people in GitHub’s latest events.' }));
}
function status(on, text, detail) { const b = $('#live'); b.classList.toggle('on', on); $('span', b).textContent = text; b.setAttribute('aria-pressed', settings.live); if (detail) note.textContent = detail; }
async function poll() {
  clearTimeout(timer); if (!settings.live || document.hidden) return;
  let wait = EVERY;
  try {
    const r = await fetch(`https://api.github.com/repos/${data.repo}/events?per_page=100`, { headers: etag ? { 'If-None-Match': etag } : {}, cache: 'no-store' });
    if (r.status === 200) {
      etag = r.headers.get('etag') || ''; const list = await r.json(), fresh = new Set();
      for (const e of list) if (!seen.has(e.id)) { seen.set(e.id, e); if (polled) fresh.add(e.id); }
      const first = !polled; polled = true; if (first) for (const e of list) if (Date.now() - new Date(e.created_at) < 36e5) fresh.add(e.id);
      paint(fresh);
    }
    if (r.status === 403 || r.status === 429) { const reset = Number(r.headers.get('x-ratelimit-reset')) * 1000; wait = Math.max(EVERY, reset - Date.now() + 5000 || 0); status(false, 'Waiting', `GitHub's hourly limit is used up. Trying again at ${new Date(Date.now() + wait).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' })}.`); }
    else if (r.ok || r.status === 304) status(true, 'Live', `Checked ${new Date().toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' })}. GitHub can report events a few minutes late.`);
    else status(false, 'Waiting', `GitHub answered ${r.status}. Trying again in 2 minutes.`);
  } catch { status(false, 'Offline', 'Could not reach GitHub. Trying again in 2 minutes.'); }
  try { const q = await (await fetch('queue.json', { cache: 'no-cache' })).json(); if (q.updated > data.updated) $('#toast').hidden = false; } catch {}
  timer = setTimeout(poll, Math.min(wait, 36e5));
}
function live() { clearTimeout(timer); if (settings.live) poll(); else status(false, 'Paused', 'Live activity is paused.'); }
$('#live').onclick = () => { settings.live = !settings.live; save(); live(); };
$('#people').onchange = e => { settings.people = e.target.checked; save(); paint(); };
document.addEventListener('visibilitychange', () => { if (!document.hidden) live(); });
$('#toast button').onclick = () => location.reload();

// ---------- search ----------
const ask = $('#ask'), hits = $('#hits'), palette = $('#palette');
const entries = [
  ...tabs.map(a => ({ kind: 'View', text: a.childNodes[1].textContent, href: a.hash, icon: `nav [href="${a.hash}"]` })),
  { kind: 'Setting', text: 'Change theme and settings', run: () => $('#settings').showModal(), icon: '#gear' },
  ...data.prs.map(p => ({ kind: `#${p.n}`, text: p.title, find: `#${p.n} ${p.title} ${p.author}`, href: `${gh}/pull/${p.n}`, icon: 'nav [href="#review"]' })),
  ...$$('#issues .row').map(r => { const a = $('h3 a', r); return { kind: '#' + a.href.split('/').pop(), text: a.textContent, find: r.dataset.text, href: a.href, icon: 'nav [href="#issues"]' }; }),
];
let found = [], at = 0;
function mark(i) { at = i; [...hits.children].forEach((li, n) => { if (li.role === 'option') li.setAttribute('aria-selected', n === i); }); const li = hits.children[i]; if (li && li.id) { ask.setAttribute('aria-activedescendant', li.id); li.scrollIntoView({ block: 'nearest' }); } }
function search() {
  const parts = ask.value.toLowerCase().split(/\s+/).filter(Boolean);
  found = entries.filter(e => { const t = (e.find || e.text).toLowerCase(); return parts.every(w => t.includes(w)); }).slice(0, 12);
  hits.replaceChildren(...found.map((e, i) => { const li = make('li', { id: `hit-${i}`, role: 'option' }, icon(e.icon === '#gear' ? '#gear' : e.icon), make('span', { textContent: e.text }), make('small', { textContent: e.kind })); li.onclick = () => run(e); li.onpointermove = () => { if (at !== i) mark(i); }; return li; }));
  if (!found.length) hits.append(make('li', { textContent: 'No match in open pull requests or new issues.' }));
  mark(0);
}
function run(e) { palette.close(); if (e.run) e.run(); else if (e.href[0] === '#') location.hash = e.href; else open(e.href, '_blank', 'noopener'); }
function openSearch() { ask.value = ''; search(); palette.showModal(); ask.focus(); }
$('#find').onclick = openSearch; ask.oninput = search;
ask.onkeydown = e => { const by = { ArrowDown: 1, ArrowUp: -1 }[e.key]; if (by && found.length) { e.preventDefault(); mark((at + by + found.length) % found.length); } if (e.key === 'Enter' && found[at]) { e.preventDefault(); run(found[at]); } };
addEventListener('keydown', e => { const typing = e.target.closest('input,select,textarea'); if ((e.key === '/' && !typing) || (e.key === 'k' && (e.ctrlKey || e.metaKey))) { if (!$('dialog[open]')) { e.preventDefault(); openSearch(); } } });

// ---------- small things ----------
for (const b of $$('.replay')) b.onclick = () => { for (const li of $$('.bars i', b.closest('.time'))) { const s = getComputedStyle(li), from = +s.getPropertyValue('--from'), to = +s.getPropertyValue('--to'); li.animate([{ transform: 'scaleX(0)' }, { transform: 'scaleX(1)' }], { pseudoElement: '::before', duration: to * 3000, delay: from * 3000, fill: 'backwards' }); } };
for (const b of $$('.cmd .btn')) b.onclick = async () => { const code = b.previousElementSibling, label = $('span', b); try { await navigator.clipboard.writeText(code.textContent); label.textContent = 'Copied'; } catch { getSelection().selectAllChildren(code); label.textContent = 'Selected'; } setTimeout(() => { label.textContent = 'Copy'; }, 2000); };
$('#stale').hidden = Date.now() - new Date(data.updated) < 8 * 36e5;
apply(); route(true); live();
