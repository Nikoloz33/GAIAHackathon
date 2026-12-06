// Collapsible sidebar shared by /app and /admin.
// Desktop: the sidebar slides away and the menu button appears in the header; the choice is remembered.
// Narrow screens (<= 840px): the sidebar is an overlay opened by the menu button, closed by the scrim or the close button.
(() => {
  const KEY = 'mandati.sideCollapsed';
  const narrow = matchMedia('(max-width:840px)');
  const layout = document.querySelector('.layout'), side = document.getElementById('side'), scrim = document.getElementById('scrim');
  if (!layout || !side) return;
  const setDesktop = open => {
    layout.classList.toggle('collapsed', !open);
    side.toggleAttribute('inert', !open);
    try { localStorage.setItem(KEY, open ? '0' : '1') } catch (_) {}
  };
  const setOverlay = open => { side.classList.toggle('open', open); scrim && scrim.classList.toggle('open', open) };
  window.openSide = () => narrow.matches ? setOverlay(true) : setDesktop(true);
  window.closeSide = () => narrow.matches ? setOverlay(false) : setDesktop(false);
  window.closeOverlay = () => setOverlay(false);  // after picking something in the menu: hide the overlay, keep a desktop sidebar open
  const apply = () => {
    if (narrow.matches) { side.removeAttribute('inert'); setOverlay(false) }
    else { let c = false; try { c = localStorage.getItem(KEY) === '1' } catch (_) {} layout.classList.toggle('collapsed', c); side.toggleAttribute('inert', c) }
  };
  apply(); narrow.addEventListener('change', apply);
  document.querySelectorAll('.menu-btn').forEach(b => b.addEventListener('click', window.openSide));
  document.querySelectorAll('.side-close').forEach(b => b.addEventListener('click', window.closeSide));
  scrim && scrim.addEventListener('click', () => setOverlay(false));
})();
