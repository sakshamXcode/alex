// troupe home — Weather widget: now, next hours, rain alert, change city. Data comes only from
// the weather worker (Open-Meteo for the city you set); off until enabled — never an IP lookup, never fake numbers.

const ICON = { clear: '☀', sun: '☀', cloud: '☁', overcast: '☁', rain: '☂', drizzle: '☂', storm: '⚡', thunder: '⚡', snow: '❄', fog: '≋', mist: '≋', haze: '≋' };
const icon = (s) => { s = String(s || '').toLowerCase(); for (const k of Object.keys(ICON)) if (s.includes(k)) return ICON[k]; return '◌'; };

// Forecast labels arrive as ISO strings ("2026-11-16T01:00"); show "01:00", or a day name for date-only / next-day entries.
const DAYS = ['Sun', 'Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat'];
const label = (t, first) => {
  const m = /^(\d{4})-(\d\d)-(\d\d)(?:[T ](\d\d):(\d\d))?/.exec(String(t || '')); if (!m) return String(t || '');
  const day = DAYS[new Date(+m[1], +m[2] - 1, +m[3]).getDay()];
  if (m[4] == null) return day;
  const f = /^(\d{4})-(\d\d)-(\d\d)/.exec(String(first || '')); const other = f && f[0] !== m[0].slice(0, 10);
  return `${other ? day + ' ' : ''}${m[4]}:${m[5]}`;
};

export default {
  id: 'weather', title: 'Weather', aliases: ['weather', 'forecast', 'rain'], layout: { x: 4, y: 3, w: 3, h: 4 },
  off(s) {
    if (!s.weather_enabled) return { why: 'Weather is a network call, so it stays off until you switch it on.', needs: ['weather_enabled: on', s.city || s.lat != null ? null : 'your city (no IP lookup)'], how: 'troupe alex settings → weather_enabled, city' };
    if (!s.city && s.lat == null) return { why: 'Weather is on but has no place yet.', needs: ['your city'], how: 'troupe alex settings → city' };
    return null;
  },
  mount(body, ctx) {
    let d = null;
    const draw = () => {
      if (!d) { body.innerHTML = '<div class="wait">Waiting for the first weather update…</div>'; return; }
      const now = d.now || d.current || {}; const u = (typeof d.units === 'object' ? d.units.temperature_2m : d.units) || '°C';
      const temp = now.temp ?? now.temperature; const desc = now.text || now.desc || now.summary || now.condition || '';
      const hours = (d.next || d.hours || d.hourly || []).slice(0, 8); const t0 = hours.length ? (hours[0].t || hours[0].time) : '';
      body.innerHTML = `<div class="row" style="align-items:flex-end"><div class="big">${temp != null ? Math.round(temp) : '–'}<span class="muted" style="font-size:.45em">${ctx.esc(u)}</span></div>
          <div style="font-size:30px;margin-left:6px;opacity:.8" aria-hidden="true">${icon(desc || now.icon)}</div></div>
        <div style="margin-top:6px">${ctx.esc(desc)}</div><div class="muted small">${ctx.esc(d.place || d.city || '')}${now.feels != null ? ` · feels ${Math.round(now.feels)}${ctx.esc(u)}` : ''}${d.at ? ` · ${ctx.ago(d.at)} ago` : ''}</div>
        ${d.rain_alert ? `<div class="tag warn" style="margin-top:8px">☂ ${ctx.esc(typeof d.rain_alert === 'string' ? d.rain_alert : 'Rain on the way')}</div>` : ''}
        <div class="hours">${hours.map((h) => `<div>${ctx.esc(label(h.t || h.time || '', t0))}<b>${h.temp != null ? Math.round(h.temp) + '°' : '–'}</b>${(h.rain ?? h.rain_pct) ? `<span>${Math.round(h.rain ?? h.rain_pct)}%</span>` : ''}</div>`).join('')}</div>
        <button class="btn ghost city" style="margin-top:10px">Change city</button> <button class="btn ghost refresh" style="margin-top:10px">Refresh</button>`;
      body.querySelector('.city').addEventListener('click', changeCity);
      body.querySelector('.refresh').addEventListener('click', () => ctx.api('/api/alex/refresh', { method: 'POST', body: { widget: 'weather' } }).catch((e) => ctx.toast(e.message, 'bad')));
    };
    const changeCity = async () => {
      const c = prompt('City for weather', ctx.settings().city || ''); if (c == null || !c.trim()) return;
      try { await ctx.saveSettings({ city: c.trim(), lat: null, lon: null }); await ctx.api('/api/alex/refresh', { method: 'POST', body: { widget: 'weather' } }); ctx.toast(`Weather city → ${c.trim()}`, 'good'); } catch (e) { ctx.toast(`Could not save city: ${e.message}`, 'bad'); }
    };
    return { update(x) { d = x; draw(); } };
  },
};
