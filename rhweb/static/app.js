// Every page: the sidebar (open or closed on a desktop, a drawer on a phone) and text boxes that grow
// with what is typed. The sidebar's desktop state is remembered on this device.
(function () {
  const root = document.documentElement;
  const side = document.getElementById('side');
  const phone = window.matchMedia('(max-width: 860px)');

  if (side) {
    const toggles = Array.from(document.querySelectorAll('[data-side-toggle]'));
    const inside = toggles.find(t => side.contains(t));
    const outside = toggles.find(t => !side.contains(t));
    const scrim = document.getElementById('scrim');
    const isOpen = () => phone.matches ? root.classList.contains('drawer-open') : !root.classList.contains('side-closed');

    function sync() {
      const open = isOpen();
      for (const t of toggles) t.setAttribute('aria-expanded', String(open));
      side.inert = !open;                          // a closed sidebar is out of the tab order
      if (scrim) scrim.hidden = !(open && phone.matches);
    }

    function set(open, moveFocus) {
      root.classList.add('side-anim');             // slide from here on; not on load, not when the window is resized
      if (phone.matches) root.classList.toggle('drawer-open', open);
      else {
        root.classList.toggle('side-closed', !open);
        try { localStorage.setItem('stemma.side', open ? 'open' : 'closed'); } catch (e) { /* private mode */ }
      }
      sync();
      if (moveFocus) (open ? inside : outside).focus();
    }

    for (const t of toggles) t.addEventListener('click', () => set(!isOpen(), true));
    if (scrim) scrim.addEventListener('click', () => set(false, false));
    document.addEventListener('keydown', e => { if (e.key === 'Escape' && phone.matches && isOpen()) set(false, true); });
    side.addEventListener('click', e => { if (phone.matches && e.target.closest('a')) set(false, false); });
    phone.addEventListener('change', () => { root.classList.remove('drawer-open', 'side-anim'); sync(); });
    sync();
  }

  function grow(t) {
    const fit = () => { t.style.height = 'auto'; t.style.height = t.scrollHeight + 'px'; };
    t.addEventListener('input', fit);
    fit();
  }
  document.querySelectorAll('textarea[data-grow]').forEach(grow);
})();
