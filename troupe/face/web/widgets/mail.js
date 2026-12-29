// troupe home — Mail widget: unread count, top items, flagged / needs-reply. Read-only:
// "draft a reply" asks ALEX for a draft (never sends). Off while mail_route is "off" (awaits the user's decision).

export default {
  id: 'mail', title: 'Mail', aliases: ['mail', 'email', 'inbox', 'outlook'], layout: { x: 4, y: 7, w: 3, h: 5 },
  off(s) {
    if (!s.mail_route || s.mail_route === 'off') return { why: 'Your mailbox is private data, so mail stays off until you allow it and pick a route.', needs: ['your yes to mail access in alex setup', 'a mail route: m365_connector or graph (check your organisation\'s policy for a work mailbox)'], how: 'run: alex setup' };
    return null;
  },
  mount(body, ctx) {
    let d = null;
    const draw = () => {
      if (!d) { body.innerHTML = '<div class="wait">Waiting for the first mail check…</div>'; return; }
      const items = d.items || d.top || [];
      body.innerHTML = `<div class="row" style="align-items:baseline"><div class="big">${d.unread ?? items.length}</div><span class="muted">unread${d.needs_reply != null ? ` · ${d.needs_reply} need a reply` : ''}</span></div>
        <ul class="list" style="margin-top:8px">${items.slice(0, 6).map((m, i) => `<li data-i="${i}"><div class="row"><b class="item-t" style="flex:1;min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap">${ctx.esc(m.subject || '(no subject)')}</b>
          ${m.flagged ? '<span class="tag warn">flagged</span>' : ''}${m.needs_reply ? '<span class="tag acc">reply</span>' : ''}</div>
          <div class="item-m"><span>${ctx.esc(m.from || '')}</span>${m.at ? `<span>${ctx.ago(m.at)}</span>` : ''}</div>
          ${m.summary ? `<div class="muted small clamp2">${ctx.esc(m.summary)}</div>` : ''}
          <div class="item-a">${ctx.safeUrl(m.link || m.web_link) ? `<a class="btn" href="${ctx.esc(m.link || m.web_link)}" target="_blank" rel="noopener noreferrer">Open in Outlook</a>` : ''}<button class="btn draft">Draft a reply</button></div></li>`).join('')}</ul>`;
    };
    body.addEventListener('click', (e) => {
      const li = e.target.closest('li[data-i]'); if (!li || !e.target.closest('.draft')) return;
      const m = (d.items || d.top || [])[+li.dataset.i]; if (m) ctx.say(`draft a reply to the mail "${m.subject || ''}" (draft only, do not send)`, { mail: m.id });
    });
    return { update(x) { d = x; draw(); } };
  },
};
