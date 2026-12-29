for (const deck of document.querySelectorAll('.deck')) {
  const slides = [...deck.querySelectorAll('figure')];
  const step = deck.querySelector('.steps');
  let current = 0;
  const show = n => {
    current = (n + slides.length) % slides.length;
    slides.forEach((s, i) => s.hidden = i !== current);
    step.querySelector('span').textContent = (current+1)+' / '+slides.length;
  };
  const [prev, next] = step.querySelectorAll('button');
  prev.addEventListener('click', () => show(current-1));
  next.addEventListener('click', () => show(current+1));
  step.hidden = false;
  deck.addEventListener('keydown', e => {
    if (e.key === 'ArrowLeft' || e.key === 'ArrowRight') {
      e.preventDefault();
      show(current + (e.key === 'ArrowLeft' ? -1 : 1));
    }
  });
}
