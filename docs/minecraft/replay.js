function enableReplay(movie) {
  const video = movie.querySelector('video');
  const play = movie.querySelector('.play');
  const swap = movie.closest('figure')?.querySelector('#switch');
  let full = false;

  function start() {
    play.hidden = true;
    video.controls = true;
    // Keep the native player available even if the browser blocks playback.
    video.play().catch(() => {});
  }

  video.controls = false;
  play.hidden = false;
  play.addEventListener('click', start);
  if (!swap) return;
  swap.addEventListener('click', event => {
    if (event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) return;
    event.preventDefault();
    full = !full;
    const previous = video.src;
    video.src = swap.href;
    swap.href = previous;
    swap.textContent = full ? 'Play last 14s' : 'Play full 39s';
    start();
  });
}

document.querySelectorAll('.movie').forEach(enableReplay);
