// Per-user token usage. Dollar totals include only charges returned by a provider.
export default {
  id: 'spending', title: 'Spending', aliases: ['spending', 'tokens', 'usage', 'cost'], layout: { x: 4, y: 14, w: 5, h: 4 },
  mount(body, ctx) {
    let data = null;
    const draw = () => {
      if (!data) { body.innerHTML = '<div class="wait">Reading local usage…</div>'; return; }
      const rep = data.report || {};
      const users = Object.entries(rep.users || {});
      if (!users.length) { body.innerHTML = '<div class="wait">No ALEX or Face model usage recorded yet.</div>'; return; }
      const n = (v) => Number(v || 0).toLocaleString();
      const usd = (p) => p.unpriced_turns && !p.reported_cost_usd ? 'n/a' : '$' + Number(p.reported_cost_usd || 0).toFixed(4);
      const cell = (p, l) => `<td data-l="${l} in / out">${n(p.input_tokens)} / ${n(p.output_tokens)}</td><td data-l="${l} USD">${usd(p)}</td>`; // data-l → labelled rows on phones
      let max = 1;
      users.forEach(([, provs]) => Object.values(provs).forEach((ss) => Object.values(ss).forEach((s) => { max = Math.max(max, s.all.total_tokens || 0); })));
      const rows = [];
      users.forEach(([user, provs]) => Object.entries(provs).forEach(([prov, ss]) => Object.entries(ss).forEach(([sid, s]) => {
        const w = Math.round(100 * (s.all.total_tokens || 0) / max);
        rows.push(`<tr><td>${ctx.esc(user)}</td><td data-l="Provider">${ctx.esc(prov)}</td><td data-l="Session" title="${ctx.esc(sid)}">${ctx.esc(String(sid).slice(0, 8))}` +
          `<div style="height:6px;background:var(--pink);border-radius:4px;width:${w}%"></div></td>${cell(s.today, 'Today')}${cell(s.week, '7 days')}${cell(s.all, 'All time')}</tr>`);
      })));
      const big = rep.biggest_session;
      body.innerHTML = '<table class="small" style="width:100%"><thead><tr><th>User</th><th>Provider</th><th>Session</th>' +
        '<th colspan="2">Today in/out, USD</th><th colspan="2">7 days</th><th colspan="2">All time</th></tr></thead><tbody>' + rows.join('') + '</tbody></table>' +
        (big ? `<div class="small" style="margin-top:8px">Biggest session: <b>${ctx.esc(big.provider)}</b> ${ctx.esc(String(big.session).slice(0, 8))} (${ctx.esc(big.user)}) ${n(big.total_tokens)} tokens</div>` : '') +
        `<div class="small muted" style="margin-top:8px">USD is provider-reported only; n/a means the provider gave no price. ${ctx.esc(data.note || '')}</div>`;
    };
    let busy = false; // one request at a time: replayed alex_state events must not flood the browser's connection pool
    const refresh = async () => { if (busy) return; busy = true; try { data = await ctx.api('/api/alex/spending'); draw(); } catch (e) { body.textContent = 'Spending view unavailable.'; } finally { busy = false; } };
    ctx.on('turn_end', refresh);
    ctx.on('alex_state', (ev) => { if ((ev.data || {}).tokens_today != null) refresh(); });
    refresh();
    return { update(d) { if (d) { data = d; draw(); } } };
  },
};
