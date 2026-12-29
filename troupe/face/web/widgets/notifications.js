// troupe home — Notifications widget: everything that needs you, one list, act / dismiss / snooze.
// Any action with requires_tap gets a "Tap to confirm" button — voice and ui_command can never press it.

const LEVEL = { error: 'bad', alert: 'bad', warn: 'warn', warning: 'warn', suggest: 'warn', info: 'acc', ok: 'good' };

export default {
  id: 'notifications', title: 'Notifications', aliases: ['notifications', 'alerts', 'notification', 'inbox of things'], layout: { x: 9, y: 3, w: 3, h: 5 },
  mount(body, ctx) {
    const items = new Map(); const gone = JSON.parse(ctx.store('troupe.home.notes') || '{}'); // id → until (ms), Infinity-ish for dismissed
    const keep = () => { const now = Date.now(); for (const k of Object.keys(gone)) if (gone[k] < now) delete gone[k]; ctx.store('troupe.home.notes', JSON.stringify(gone)); };
    const add = (n) => { if (n && n.id != null) items.set(String(n.id), { ...items.get(String(n.id)), ...n, at: n.at || n.ts || new Date().toISOString() }); };
    const draw = () => {
      const now = Date.now(); const list = [...items.values()].filter((n) => !(gone[n.id] > now) && !n.done).sort((a, b) => String(b.at).localeCompare(String(a.at)));
      if (!list.length) { body.innerHTML = '<div class="wait">All clear — nothing needs you.</div>'; return; }
      body.innerHTML = `<ul class="list">${list.slice(0, 20).map((n) => `<li class="note" data-id="${ctx.esc(n.id)}"><span class="dot ${LEVEL[n.level] || ''}"></span><div style="flex:1;min-width:0">
        <div>${ctx.esc(n.text || n.summary || '')}</div><div class="item-m"><span>${ctx.esc(n.source || '')}</span><span>${ctx.ago(n.at)}</span>${n.result ? `<span>${ctx.esc(n.result)}</span>` : ''}</div>
        <div class="item-a">${(n.actions || []).map((a, i) => { const lb = ctx.esc(a.label || a.id || a.action || 'Do it');
          return a.requires_tap ? `<button class="btn tap" data-a="${i}" title="Needs your tap — voice cannot confirm this">Tap to confirm · ${lb}</button>` : `<button class="btn" data-a="${i}">${lb}</button>`; }).join('')}
          <button class="btn ghost" data-x="snooze" title="Hide for an hour">Snooze</button><button class="btn ghost" data-x="dismiss">Dismiss</button></div></div></li>`).join('')}</ul>`;
    };
    body.addEventListener('click', async (e) => {
      const li = e.target.closest('li[data-id]'); const b = e.target.closest('button'); if (!li || !b) return;
      const n = items.get(li.dataset.id); if (!n) return;
      if (b.dataset.x) { gone[n.id] = Date.now() + (b.dataset.x === 'snooze' ? 3600e3 : 365 * 864e5); keep(); ctx.event('notification_action', { id: n.id, action: b.dataset.x }); draw(); return; }
      const a = (n.actions || [])[+b.dataset.a]; if (!a) return;
      b.disabled = true;
      try { const r = await ctx.act(n, a); if (r != null) { n.result = r; n.done = !!a.closes; } } catch (err) { n.result = `Failed: ${err.message}`; }
      draw();
    });
    ctx.on('notification', (ev) => { add(ev.data); draw(); });
    draw();
    return { update(d) { for (const n of Array.isArray(d) ? d : (d && d.items) || []) add(n); draw(); } };
  },
};
