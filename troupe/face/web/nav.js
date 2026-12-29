// Obey "come back" / "open my desk" on every ALEX screen. Only ALEX's own window (a tab that has
// shown Home) listens, so ordinary browser tabs are never moved and open no extra connection.
const PAGES = { home: '/home', desk: '/', control: '/control', cosmos: '/cosmos', guide: '/guide', live: '/live' };
const qs = new URLSearchParams(location.search);
const last = location.pathname.split('/').pop().replace('.html', '');
const page = !last || last === 'index' ? 'desk' : last;

function read(key) { try { return sessionStorage.getItem(key); } catch (e) { return null; } }
try { if (page === 'home') sessionStorage.setItem('alex.window', '1'); } catch (e) { /* storage blocked */ }
const token = qs.get('t') || read('troupe.token') || '';

// Inside ALEX's controller (a frame) the controller changes the screen, so nothing is done here.
if (window.parent === window && token && qs.get('demo') !== '1' && read('alex.window') === '1') {
  const cid = Math.random().toString(36).slice(2, 12).padEnd(8, '0');
  const es = new EventSource(`/api/stream?t=${encodeURIComponent(token)}&nav=${page}&cid=${cid}`);
  es.addEventListener('ui_command', (e) => {
    let d; try { d = JSON.parse(e.data).data || {}; } catch (err) { return; }
    if (d.action !== 'goto' || !PAGES[d.target] || d.target === page) return;
    es.close();
    location.href = d.target === 'desk' ? `/?t=${encodeURIComponent(token)}` : PAGES[d.target];
  });
  addEventListener('pagehide', () => es.close());
  addEventListener('pageshow', (e) => { if (e.persisted) location.reload(); });
}
