// troupe home — Trackers widget: things the user asked ALEX to watch (e.g. a bike and a phone they want to buy).
// Each card shows the latest check (headline, price, best financing option, advice + why), when the next check is due, and the
// news found. Checks run every few hours while ALEX is awake; "Check now" runs one at once. Data: widget_update
// "trackers" from the Face server (store: ~/.troupe/alex/trackers.json).
const REC = { 'finance now': 'warn', 'emi now': 'warn', 'buy outright now': 'good', 'wait and save': 'acc', 'wait and pay down': 'acc', hold: '' };
const tone = (r) => REC[String(r || '').toLowerCase()] ?? '';
const safeUrl = (u) => (/^https?:\/\//i.test(String(u || '')) ? String(u) : ''); // never javascript: or data: links from the web
const hrs = (s) => (s <= 0 ? 'due now' : s < 3600 ? `in ${Math.ceil(s / 60)}m` : `in ${(s / 3600).toFixed(1)}h`);

export default {
  id: 'trackers', title: 'Trackers', aliases: ['trackers', 'tracker', 'tracking', 'watchlist', 'purchases'], layout: { x: 0, y: 19, w: 12, h: 6 },
  off() { return null; },
  mount(body, ctx) {
    let d = null; const open = new Set();
    const act = (b) => ctx.api('/api/alex/trackers', { method: 'POST', body: b });
    const card = (t) => {
      const L = t.latest || {}; const news = (Array.isArray(L.news) ? L.news : []).filter((n) => n && typeof n === 'object').slice(0, 4);
      return `<article class="trk" data-id="${ctx.esc(t.id)}">
  <div class="row" style="justify-content:space-between;align-items:baseline;gap:8px;flex-wrap:wrap">
    <b style="font-size:1.05em">${ctx.esc(t.name)}</b>
    ${t.running ? '<span class="tag acc">checking…</span>' : L.recommendation ? `<span class="tag ${tone(L.recommendation)}">${ctx.esc(L.recommendation)}</span>` : '<span class="tag">first check pending</span>'}
  </div>
  ${L.headline ? `<div style="margin-top:4px">${ctx.esc(L.headline)}</div>` : ''}
  <div class="muted small" style="margin-top:4px">${L.price ? `💰 ${ctx.esc(L.price)}${L.price_change && L.price_change !== 'unknown' ? ` (${ctx.esc(L.price_change)})` : ''} · ` : ''}${L.emi ? `🏦 ${ctx.esc(L.emi)}` : ''}</div>
  ${L.reason ? `<div class="small" style="margin-top:4px">${ctx.esc(L.reason)}</div>` : ''}
  <div class="muted small" style="margin-top:6px">${t.last_run ? `checked ${ctx.ago(t.last_run)} ago · next ${hrs(t.next_due_in_s)}` : 'not checked yet'} · every ${t.interval_h || 3}h${t.paused ? ' · paused' : ''}</div>
  <div class="row" style="gap:6px;margin-top:8px;flex-wrap:wrap">
    <button class="btn ghost" data-do="check" ${t.running ? 'disabled' : ''}>Check now</button>
    <button class="btn ghost" data-do="more">${open.has(t.id) ? 'Less' : 'News & history'}</button>
    <button class="btn ghost" data-do="pause">${t.paused ? 'Resume' : 'Pause'}</button>
    ${t.chat_id ? `<a class="btn ghost" href="${ctx.deskHref ? ctx.deskHref() : 'index.html'}" target="_blank" rel="noopener">Worker on Desk</a>` : ''}
  </div>
  ${open.has(t.id) ? `<div class="trk-more small" style="margin-top:8px">
    ${news.length ? '<b>News</b><ul>' + news.map((n) => `<li>${safeUrl(n.url) ? `<a href="${ctx.esc(safeUrl(n.url))}" target="_blank" rel="noopener">${ctx.esc(n.title || n.url)}</a>` : ctx.esc(n.title || '')}${n.date ? ` <span class="muted">${ctx.esc(n.date)}</span>` : ''}</li>`).join('') + '</ul>' : '<div class="muted">No news items in the last check.</div>'}
    ${L.text ? `<details><summary>Full answer</summary><div style="white-space:pre-wrap">${ctx.esc(L.text)}</div></details>` : ''}
    ${(t.history || []).length ? '<b>Earlier</b><ul>' + t.history.map((h) => `<li><span class="muted">${ctx.ago(h.at)} ago</span> · ${ctx.esc(h.recommendation || '?')} · ${ctx.esc(h.headline || '')}</li>`).join('') + '</ul>' : ''}
    ${L.next_watch ? `<div class="muted">Next time: ${ctx.esc(L.next_watch)}</div>` : ''}
  </div>` : ''}
</article>`;
    };
    const draw = () => {
      const items = (d && d.items) || [];
      if (!items.length) { body.innerHTML = '<div class="wait">No trackers yet. Tell ALEX what to watch, e.g. “track the Royal Enfield Himalayan”.</div>'; return; }
      body.innerHTML = `<div class="trk-grid">${items.map(card).join('')}</div>`;
    };
    body.addEventListener('click', async (e) => {
      const b = e.target.closest('[data-do]'); if (!b) return; const id = b.closest('.trk').dataset.id;
      if (b.dataset.do === 'more') { open.has(id) ? open.delete(id) : open.add(id); draw(); return; }
      try {
        if (b.dataset.do === 'check') { b.disabled = true; b.textContent = 'Starting…'; await act({ action: 'check', ref: id }); ctx.toast('Check started', 'good'); }
        if (b.dataset.do === 'pause') { const t = d.items.find((x) => x.id === id); await act({ action: 'update', ref: id, paused: !t.paused }); }
      } catch (err) { ctx.toast(err.message, 'bad'); }
    });
    // ticking "next in …" without refetching
    const tick = setInterval(() => { if (d && d.items) { d.items.forEach((t) => { if (t.next_due_in_s > 0) t.next_due_in_s -= 60; }); if (!body.querySelector('details[open]')) draw(); } }, 60000);
    if (!ctx.demo) ctx.api('/api/alex/trackers').then((x) => { if (!d) { d = x; draw(); } }).catch(() => {});
    draw();
    return { update(x) { d = x; draw(); }, destroy() { clearInterval(tick); } };
  },
};
