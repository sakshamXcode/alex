// troupe home — Dev news widget: top stories from the news worker; "find more" goes to ALEX
// (news.deepen), "save" keeps a local list. Off until news_enabled — no feed is fetched by the browser.

export default {
  id: 'news', title: 'Dev news', aliases: ['news', 'dev news', 'stories', 'hacker news', 'headlines'], layout: { x: 7, y: 2, w: 5, h: 5 },
  off(s) { return s.news_enabled ? null : { why: 'Dev news fetches Hacker News and release feeds, so it waits for your yes.', needs: ['news_enabled: on', 'feeds to follow (default: Hacker News)'], how: 'troupe alex settings → news_enabled, news_feeds' }; },
  mount(body, ctx) {
    let d = null; const saved = new Set(JSON.parse(ctx.store('troupe.home.saved') || '[]'));
    const draw = () => {
      const items = (d && (d.items || d.stories)) || [];
      if (!d) { body.innerHTML = '<div class="wait">Waiting for the first news update…</div>'; return; }
      if (!items.length) { body.innerHTML = '<div class="wait">No new stories since the last check. <button class="btn ghost refresh-news">Refresh</button></div>'; return; }
      body.innerHTML = `<button class="btn ghost refresh-news" style="margin-bottom:8px">Refresh</button><ul class="list">${items.slice(0, 12).map((it, i) => `<li data-i="${i}">
        ${ctx.safeUrl(it.url) ? `<a class="item-t" href="${ctx.esc(it.url)}" target="_blank" rel="noopener noreferrer">${ctx.esc(it.title)}</a>` : `<span class="item-t">${ctx.esc(it.title)}</span>`}
        <div class="item-m"><span>${ctx.esc(it.source || '')}</span>${it.score != null ? `<span>▲ ${it.score}</span>` : ''}${it.comments != null ? `<span>${it.comments} comments</span>` : ''}
          <span class="spacer"></span><button class="btn ghost more" title="ALEX researches this story">Find more</button>
          <button class="btn ghost save" aria-pressed="${saved.has(String(it.id || it.url))}">${saved.has(String(it.id || it.url)) ? '★ Saved' : '☆ Save'}</button></div>
        ${it.summary ? `<div class="muted small clamp2" style="margin-top:4px">${ctx.esc(it.summary)}</div>` : ''}</li>`).join('')}</ul>`;
    };
    body.addEventListener('click', (e) => {
      if (e.target.closest('.refresh-news')) { ctx.api('/api/alex/refresh', { method: 'POST', body: { widget: 'news' } }).catch((err) => ctx.toast(err.message, 'bad')); return; }
      const li = e.target.closest('li[data-i]'); if (!li) return; const it = ((d && (d.items || d.stories)) || [])[+li.dataset.i]; if (!it) return;
      if (e.target.closest('.more')) ctx.say(`find more on this news: ${it.title}`, { item: it.id || it.url });
      if (e.target.closest('.save')) { const k = String(it.id || it.url); saved.has(k) ? saved.delete(k) : saved.add(k); ctx.store('troupe.home.saved', JSON.stringify([...saved])); draw(); }
    });
    return { update(x) { d = x; draw(); } };
  },
};
