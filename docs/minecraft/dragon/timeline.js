// The chart uses recorded input times and the agent's visible bar measurement.
// Seconds are relative to the last camera movement. The kill followed the last click by 33 ms.
(() => {
  const { frames, clicks } = JSON.parse(document.querySelector('#fight-data').textContent);
  const chart = document.querySelector('#fight-chart');
  const range = chart.querySelector('input');
  const image = document.querySelector('#fight-frame');
  const note = document.querySelector('#fight-note');
  const cursor = chart.querySelector('.cursor');
  const output = chart.querySelector('output');
  const buttons = chart.querySelectorAll('[data-time]');
  // Each frame records elapsed seconds, visible bar width in pixels and the JPEG filename stem.
  const initialWidth = frames[0][1];
  const x = time => Math.max(0, time / range.max * 1000).toFixed(2);
  const y = pixels => (112 - pixels / initialWidth * 100).toFixed(2);
  const bar = frames.map(([time, pixels], i) =>
    (i ? 'H' + x(time) + 'V' : 'M0 ') + y(pixels)).join(' ') + ' H1000';
  chart.querySelector('#bar-line').setAttribute('d', bar);
  const tick = t => 'M' + x(t) + ' 124v24';
  chart.querySelector('#attack-clicks').setAttribute('d', clicks.slice(0, -1).map(tick).join(' '));
  chart.querySelector('#finish-click').setAttribute('d', tick(clicks.at(-1)));

  const moments = [
    [0, 'The agent waits at the fountain, looking straight up.'],
    [21.76, 'The first swings have no visible effect. The pink bar stays the same length.'],
    [30.9, 'The first landing brings the bar down from 236 to 144 pixels.'],
    [53.2, 'A few more swings leave the bar unchanged. Then 32 seconds pass between clicks.'],
    [97.7, 'The dragon returns. The bar drops from 144 to 52 pixels.'],
    [129, 'The agent stays in place. Almost 47 seconds pass between swings.'],
    [175.5, 'On the third landing, the dragon’s health bar shrinks to a sliver.'],
    [194.7, 'The program stops when it can no longer see any pink. The dragon is still alive.'],
    [199.09, 'The first swing of a separate command kills the dragon.']
  ];

  function show() {
    const time = range.valueAsNumber;
    const count = clicks.filter(t => t <= time).length;
    const [at, pixels, file] = frames.reduce((a, b) =>
      Math.abs(a[0] - time) <= Math.abs(b[0] - time) ? a : b);
    const clock = Math.floor(time / 60) + ':' + String(Math.floor(time % 60)).padStart(2, '0');
    const stats = clock + ' · ' + count + (count === 1 ? ' swing' : ' swings') + ' · Bar length ' + pixels + ' px';
    cursor.style.left = time / range.max * 100 + '%';
    output.textContent = stats;
    range.setAttribute('aria-valuetext', stats);
    note.textContent = moments.filter(([t]) => t <= time).at(-1)[1];
    const src = 'run06/' + file + '.jpg';
    if (image.getAttribute('src') !== src) image.src = src;
    image.alt = 'Dragon run 06, axe fight at ' + Math.max(0, at).toFixed(1) + ' seconds. The visible health bar spans ' + pixels + ' pixels.';
    for (const button of buttons) {
      button.setAttribute('aria-pressed', Number(button.dataset.time) === time);
    }
  }

  range.addEventListener('input', show);
  for (const button of buttons) {
    button.addEventListener('click', () => {
      range.value = button.dataset.time;
      show();
    });
  }
  show();
  chart.hidden = false;
})();
