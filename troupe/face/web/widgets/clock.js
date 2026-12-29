// troupe home — Clock & focus widget: time, date, today's focus (local), a focus timer. No server.

export default {
  id: 'clock', title: 'Clock & focus', aliases: ['clock', 'time', 'focus', 'timer'], layout: { x: 9, y: 0, w: 3, h: 3 },
  mount(body, ctx) {
    const day = new Date().toISOString().slice(0, 10);
    body.innerHTML = `<div class="clock"><div class="time" aria-live="off"></div><div class="muted small date"></div>
      <input class="focus" placeholder="Today's focus…" aria-label="Today's focus" style="margin-top:12px">
      <div class="row" style="margin-top:10px"><button class="btn tmr">Start focus · 25 min</button><span class="muted small left"></span></div></div>`;
    const $ = (s) => body.querySelector(s);
    const f = $('.focus'); f.value = ctx.store(`troupe.home.focus.${day}`) || '';
    f.addEventListener('change', () => ctx.store(`troupe.home.focus.${day}`, f.value));
    let end = Number(ctx.store('troupe.home.timer') || 0);
    const tick = () => {
      const d = new Date();
      $('.time').textContent = d.toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' });
      $('.date').textContent = d.toLocaleDateString([], { weekday: 'long', day: 'numeric', month: 'long' });
      const left = end - Date.now();
      if (end && left <= 0) { end = 0; ctx.store('troupe.home.timer', '0'); ctx.toast('Focus block done — take a breath.', 'good'); }
      $('.tmr').textContent = end ? 'Stop focus' : 'Start focus · 25 min';
      $('.left').textContent = end ? `${Math.ceil(left / 60000)} min left` : '';
    };
    $('.tmr').addEventListener('click', () => { end = end ? 0 : Date.now() + 25 * 60000; ctx.store('troupe.home.timer', String(end)); tick(); });
    tick(); setInterval(tick, 15000);
    return { update() {} };
  },
};
