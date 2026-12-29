// troupe — starfield backdrop: twinkling stars with parallax drift and a rare shooting star. One canvas, ~60 fps off when hidden.
(function () {
  if (document.getElementById('stars')) return;
  var c = document.createElement('canvas'); c.id = 'stars'; c.setAttribute('aria-hidden', 'true');
  document.body.insertBefore(c, document.body.firstChild);
  var g = c.getContext('2d'), W = 0, H = 0, S = [], shoot = null, still = window.matchMedia && matchMedia('(prefers-reduced-motion: reduce)').matches;
  function size() {
    var d = Math.min(window.devicePixelRatio || 1, 2); W = c.width = innerWidth * d; H = c.height = innerHeight * d; c.style.width = innerWidth + 'px'; c.style.height = innerHeight + 'px';
    var n = Math.min(260, Math.round(innerWidth * innerHeight / 7000)); S = [];
    for (var i = 0; i < n; i++) S.push({ x: Math.random() * W, y: Math.random() * H, r: (Math.random() * 1.3 + .3) * d, t: Math.random() * 6.28, v: .4 + Math.random() * 1.6, z: Math.random() * .25 + .05, h: Math.random() < .2 ? 210 : (Math.random() < .5 ? 40 : 0) });
  }
  function frame(ts) {
    g.clearRect(0, 0, W, H);
    for (var i = 0; i < S.length; i++) {
      var s = S[i], a = still ? .8 : .35 + .65 * Math.abs(Math.sin(s.t + ts / 1000 * s.v));
      if (!still) { s.y += s.z * .12; if (s.y > H) { s.y = 0; s.x = Math.random() * W; } }
      g.fillStyle = 'hsla(' + s.h + ',' + (s.h ? 70 : 0) + '%,' + (s.h ? 80 : 100) + '%,' + a + ')'; g.beginPath(); g.arc(s.x, s.y, s.r, 0, 6.283); g.fill();
    }
    if (!still && !shoot && Math.random() < .0016) shoot = { x: Math.random() * W * .8, y: Math.random() * H * .4, l: 0 };
    if (shoot) {
      var gr = g.createLinearGradient(shoot.x, shoot.y, shoot.x - 120, shoot.y - 60); gr.addColorStop(0, 'rgba(180,220,255,.95)'); gr.addColorStop(1, 'rgba(180,220,255,0)');
      g.strokeStyle = gr; g.lineWidth = 2; g.beginPath(); g.moveTo(shoot.x, shoot.y); g.lineTo(shoot.x - 120, shoot.y - 60); g.stroke();
      shoot.x += 16; shoot.y += 8; shoot.l++; if (shoot.l > 70) shoot = null;
    }
    if (!document.hidden) requestAnimationFrame(frame); else document.addEventListener('visibilitychange', function f() { if (!document.hidden) { document.removeEventListener('visibilitychange', f); requestAnimationFrame(frame); } });
  }
  size(); addEventListener('resize', size); requestAnimationFrame(frame);
})();
