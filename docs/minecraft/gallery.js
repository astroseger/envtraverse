for (const deck of document.querySelectorAll('.deck')) {
  const slides = [...deck.querySelectorAll('figure')];
  const step = deck.querySelector('.steps');
  const [prev, next] = step.querySelectorAll('button');
  let current = 0;
  const show = n => {
    const outgoing = slides[current];
    outgoing.querySelector('video')?.pause();
    if (outgoing.contains(document.activeElement)) {
      (n < current ? prev : next).focus({ preventScroll: true });
    }
    outgoing.inert = true;
    current = (n + slides.length) % slides.length;
    slides[current].inert = false;
    step.querySelector('span').textContent = (current + 1) + ' / ' + slides.length;
  };
  prev.addEventListener('click', () => show(current - 1));
  next.addEventListener('click', () => show(current + 1));
  step.hidden = false;
  deck.addEventListener('keydown', e => {
    if (e.target.closest('video') || e.altKey || e.ctrlKey || e.metaKey) return;
    if (e.key === 'ArrowLeft' || e.key === 'ArrowRight') {
      e.preventDefault();
      show(current + (e.key === 'ArrowLeft' ? -1 : 1));
    }
  });

  // Leave vertical scrolling, pinch zoom and the player's seek bar to the browser.
  let start;
  deck.addEventListener('touchstart', e => {
    start = e.touches.length === 1 && !e.target.closest('video, a, .steps') ? e.touches[0] : null;
  }, { passive: true });
  deck.addEventListener('touchend', e => {
    if (!start) return;
    const dx = e.changedTouches[0].clientX - start.clientX;
    const dy = e.changedTouches[0].clientY - start.clientY;
    start = null;
    if (Math.abs(dx) > 45 && Math.abs(dx) > 1.5 * Math.abs(dy)) {
      show(current + (dx < 0 ? 1 : -1));
    }
  }, { passive: true });

  // Follow direct links to a slide or its caption, including the original #finish URL.
  const revealTarget = () => {
    const target = document.getElementById(location.hash.slice(1));
    const index = slides.findIndex(slide => slide.contains(target));
    if (index !== -1 && index !== current) show(index);
  };
  revealTarget();
  window.addEventListener('hashchange', revealTarget);
}
