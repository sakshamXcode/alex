// troupe home — Agents widget: running sessions, waiting-on-you, ledger progress, from the
// existing Face watchers (/api/state) or `widget_update` agents. Approvals and stops stay behind a tap in Desk /
// Control Room — this card only links there.

const STATE = { working: ['acc', 'working'], waiting: ['warn', 'waiting on you'], idle: ['', 'idle'], done: ['good', 'done'], failed: ['bad', 'failed'] };

export default {
  id: 'agents', title: 'Agents', aliases: ['agents', 'agent', 'work', 'sessions', 'my agents', 'workers'], layout: { x: 0, y: 6, w: 4, h: 6 },
  mount(body, ctx) {
    let d = null, t = null;
    const draw = () => {
      if (!d) { body.innerHTML = '<div class="wait">Looking for your sessions…</div>'; return; }
      const list = (d.sessions || []).filter((s) => s.live !== false).slice(0, 8);
      const waiting = list.filter((s) => s.state === 'waiting').length;
      body.innerHTML = `<div class="row" style="align-items:baseline"><div class="big">${list.length}</div><span class="muted">running${waiting ? ` · <b style="color:var(--warn)">${waiting} waiting on you</b>` : ''}</span></div>
        ${list.length ? `<ul class="list" style="margin-top:8px">${list.map((s, i) => { const [tn, tl] = STATE[s.state] || ['', s.state || '']; const l = s.ledger || {};
          return `<li><div class="row"><span class="dot ${tn}"></span><span class="item-t" style="flex:1;min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap">${i + 1}. ${ctx.esc(s.title || s.id)}</span><span class="tag ${tn}">${ctx.esc(tl)}</span></div>
            <div class="item-m"><span>${ctx.esc(s.source || '')}</span><span>${ctx.esc(s.repo || '')}${s.branch ? ' · ' + ctx.esc(s.branch) : ''}</span>${l.total ? `<span>ledger ${l.done || 0}/${l.total}</span>` : ''}</div>
            ${l.total ? `<div class="bar" style="margin-top:6px"><i style="width:${(100 * (l.done || 0)) / l.total}%"></i></div>` : ''}</li>`; }).join('')}</ul>` : '<div class="wait">Nothing running right now.</div>'}
        <div class="row" style="margin-top:10px"><a class="btn" href="${ctx.deskHref()}" style="text-decoration:none">Open in Desk</a><a class="btn ghost" href="${ctx.controlHref()}" style="text-decoration:none">Stop / pause…</a></div>`;
    };
    const pull = async () => {
      if (ctx.data('agents')) return; // the agents worker owns the data when it posts
      try { const st = await ctx.api('/api/state'); d = { sessions: st.sessions || [] }; draw(); } catch (e) { if (!d) body.innerHTML = `<div class="wait">Face server not reachable (${ctx.esc(e.message)}).</div>`; }
    };
    const soon = () => { clearTimeout(t); t = setTimeout(pull, 1500); };
    ['session_update', 'turn_end', 'approval_request', 'approval_result', 'question', 'answer'].forEach((k) => ctx.on(k, soon));
    draw(); pull();
    return { update(x) { if (x) { d = x; draw(); } } };
  },
};
