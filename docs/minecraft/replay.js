function enableReplay() {
  const video = document.querySelector(".movie video");
  const play = document.querySelector(".play");
  const swap = document.querySelector("#switch");
  let full = false;

  function start() {
    play.hidden = true;
    video.controls = true;
    // If playback is blocked, the native player is still available.
    video.play().catch(() => {});
  }

  video.controls = false;
  play.hidden = false;
  play.addEventListener("click", start);
  if (!swap) return;
  swap.addEventListener("click", event => {
    if (event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) return;
    event.preventDefault();
    full = !full;
    const previous = video.src;
    video.src = swap.href;
    swap.href = previous;
    swap.textContent = full ? "Play last 14s" : "Play full 39s";
    start();
  });
}

enableReplay();
