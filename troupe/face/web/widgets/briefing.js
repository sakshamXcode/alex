// troupe home — Briefing widget: the morning summary from ALEX (mail + weather + news + work).
// Read aloud uses ALEX's local voice, with the browser voice as a fallback.
import { speakLong } from '../speech.js';

export default {
  id: 'briefing', title: 'Briefing', aliases: ['briefing', 'summary', 'morning', 'brief'], layout: { x: 4, y: 0, w: 5, h: 3 },
  off(s, d) { return s.brain_enabled || (d && d.text) ? null : { why: 'The briefing is written by ALEX, whose brain is off.', needs: ['brain_enabled: on', 'a daily token cap'], how: 'troupe alex settings → brain_enabled, daily_token_cap' }; },
  mount(body, ctx) {
    let d = null;
    const draw = () => {
      if (!d || !d.text) { body.innerHTML = '<div class="wait">No briefing yet today. Say “Alex, get me ready for the day”.</div>'; return; }
      body.innerHTML = `<p style="margin:0;font-size:17px;font-weight:300;line-height:1.55">${ctx.esc(d.text)}</p>
        ${(d.points || []).length ? `<ul class="muted" style="margin:10px 0 0;padding-left:18px">${d.points.map((p) => `<li>${ctx.esc(p)}</li>`).join('')}</ul>` : ''}
        <div class="row" style="margin-top:12px"><button class="btn read">Read aloud</button><button class="btn ghost exp">Expand</button><span class="spacer"></span><span class="muted small">${d.at ? ctx.ago(d.at) + ' ago' : ''}</span></div>`;
      body.querySelector('.read').addEventListener('click', async () => {
        const text = [d.text, ...(d.points || [])].join('. ');
        if (!ctx.demo) {
          try {
            await ctx.api('/api/guide/speak', { method: 'POST', body: { text } });
            return;
          } catch (e) { ctx.toast(`Local voice unavailable: ${e.message}`); }
        }
        if (!window.speechSynthesis) { ctx.toast('This browser cannot read aloud.'); return; }
        speakLong(text);
      });
      body.querySelector('.exp').addEventListener('click', () => ctx.exec({ action: 'zoom', target: 'briefing' }, true));
    };
    return { update(x) { d = x; draw(); } };
  },
};
