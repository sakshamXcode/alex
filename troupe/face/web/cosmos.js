// troupe Cosmos — the ALEX ecosystem as a solar system: sun = ALEX, planets = Home widgets, stations = pages,
// moons around Agents = OGAT suits, asteroid belt = code repos. Data: static map + GET /api/cosmos.
import { api, esc, chrome } from './home.js';

const $ = (id) => document.getElementById(id);
const PLANETS = [
  ['clock', 'Clock', 'Mercury — time, date and your focus timer.', 'home.html', 20, 70],
  ['briefing', 'Briefing', 'Venus — ALEX\'s morning brief of what matters today.', 'home.html', 28, 95],
  ['news', 'News', 'Earth — local news, zoom and find more by voice.', 'home.html', 36, 120],
  ['notifications', 'Alerts', 'Mars — notifications you can act on.', 'home.html', 44, 150],
  ['agents', 'Agents', 'Jupiter — your running agent work. The suits orbit here.', 'home.html', 54, 190],
  ['mail', 'Mail', 'Saturn — mail triage, drafts only on your order.', 'home.html', 63, 230],
  ['weather', 'Weather', 'Neptune — your city, hour by hour.', 'home.html', 71, 270],
  ['system', 'System', 'Uranus — load, memory, tasks; safe stop only from here.', 'control.html', 79, 310],
  ['spending', 'Spending', 'The Moon — daily AI budget and what ALEX has used.', 'home.html', 86, 350],
];
const STATIONS = [['Home', 'Mission control — all widgets.', 'home.html'], ['Control Room', 'Monitor and safely stop tasks.', 'control.html'], ['Desk', 'The Face desk: chats and sessions.', '/'], ['Guide', 'The system guide.', 'guide.html']];

function build(c) {
  const st = $('stage'); let h = '<i class="ring" style="width:0"></i>';
  PLANETS.forEach((p, i) => { const r = p[4] / 100; h += `<i class="ring" style="width:calc(${r * 2} * var(--u));height:calc(${r * 2} * var(--u))"></i>`; });
  h += `<div class="sun" id="sun" role="button" tabindex="0" aria-label="ALEX"><b>ALEX</b></div>`;
  PLANETS.forEach((p, i) => {
    const sz = p[0] === 'agents' ? 54 : p[0] === 'mail' ? 60 : p[0] === 'spending' ? 24 : 32;
    h += `<div class="orbit" style="--per:${p[5]}s;--off:${-(p[5] * ((i * 0.382) % 1)).toFixed(1)}s"><button class="pn" data-id="${p[0]}" style="--r:${p[4] / 100};--sz:${sz}px;--per:${p[5]}s;--off:${-(p[5] * ((i * 0.382) % 1)).toFixed(1)}s" aria-label="${esc(p[1])}"><span>${esc(p[1])}</span></button></div>`;
  });
  const R = .94; h += `<i class="ring" style="width:calc(${R * 2} * var(--u));height:calc(${R * 2} * var(--u));border-color:rgba(120,200,255,.28)"></i>`;
  STATIONS.forEach((s, i) => { const per = 420; h += `<div class="orbit" style="--per:${per}s;--off:${-i * per / STATIONS.length}s"><button class="pn station" data-st="${i}" style="--r:${R};--sz:20px;--per:${per}s;--off:${-i * per / STATIONS.length}s" aria-label="${esc(s[0])}"><span>${esc(s[0])}</span></button></div>`; });
  const n = Math.min((c.suits || []).length, 24);
  st.innerHTML = h;
  // moons live inside the Agents planet's orbit; they are positioned by a second spinner nested in the planet
  const ag = st.querySelector('.pn[data-id="agents"]');
  for (let i = 0; i < n; i++) { const m = document.createElement('div'); m.className = 'moon'; m.style.cssText = `--per:${6 + (i % 5)}s;--off:${-i * 1.3}s;position:absolute;left:50%;top:50%;width:0;height:0;margin:0;animation:orbit ${6 + (i % 5)}s linear infinite;animation-delay:${-i * 1.3}s`; m.innerHTML = `<i style="--mr:${34 + (i % 4) * 8}px;left:${34 + (i % 4) * 8}px" title="${esc(c.suits[i])}"></i>`; ag.appendChild(m); }
  // asteroid belt = repos (between Jupiter and Saturn)
  const belt = document.createElement('div'); belt.className = 'belt'; belt.style.cssText = 'position:absolute;inset:0;pointer-events:none'; let b = '';
  for (let i = 0; i < 90; i++) { const a = Math.random() * 6.283, r = (.585 + Math.random() * .03) * 50; b += `<i style="left:${50 + Math.cos(a) * r}%;top:${50 + Math.sin(a) * r}%"></i>`; }
  belt.innerHTML = b; st.appendChild(belt);
  st.addEventListener('click', (e) => {
    const p = e.target.closest('.pn'), s = e.target.closest('.sun');
    st.querySelectorAll('.pn.on').forEach((x) => x.classList.remove('on'));
    if (p) { p.classList.add('on'); const d = p.dataset.st != null ? STATIONS[p.dataset.st] : PLANETS.find((x) => x[0] === p.dataset.id); info(p.dataset.st != null ? d[0] : d[1], p.dataset.st != null ? d[1] : d[2], p.dataset.st != null ? d[2] : d[3], p.dataset.id === 'agents' ? c.suits : null); }
    else if (s) info('ALEX', 'The sun. The brain, the voice and the router. Every world here reports to him. Command him from the bar on Home.', 'home.html');
  });
}
function info(t, d, href, moons) {
  $('info').innerHTML = `<h2>${esc(t)}</h2><p>${esc(d)}</p>${moons && moons.length ? `<p>${moons.length} suits in orbit:</p><div class="moons">${moons.map((m) => `<span>${esc(m)}</span>`).join('')}</div>` : ''}<a class="chip-btn accent" href="${esc(href)}">Open</a>`;
}
async function boot() {
  chrome(); let c = { suits: [], repos: [] };
  try { c = await api('/api/cosmos'); } catch (e) { /* the map still draws without live counts */ }
  $('cs-sub').textContent = `ALEX is the sun · ${PLANETS.length} widgets · ${STATIONS.length} stations · ${(c.suits || []).length} suits · ${(c.repos || []).length} repos`;
  build(c);
}
boot();
