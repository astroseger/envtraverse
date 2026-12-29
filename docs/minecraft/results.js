// Preserve links from the combat report and earlier versions of the page.
function revealResults() {
  const target = document.getElementById(location.hash.slice(1));
  const results = document.getElementById("results");
  if (results.contains(target)) results.open = true;
}

revealResults();
window.addEventListener("hashchange", revealResults);

// The static table shows the full five-day results even without JavaScript.
async function enableTimeComparison() {
  const response = await fetch("runs.csv");
  if (!response.ok) return;

  // The exported fields are plain identifiers and numbers without quoted commas.
  const lines = (await response.text()).trim().split(/\r?\n/);
  const runs = lines.slice(1).map(line => {
    const [model, , task, , outcome, seconds] = line.split(",");
    return { model, task, outcome, seconds: Number(seconds) };
  });

  const cutoffs = document.querySelector(".cutoffs");
  const hours = document.querySelector("#hours");
  const cells = document.querySelectorAll("#results td");
  const headings = document.querySelectorAll("#results thead th");
  const attempts = Array.from(cells, cell => {
    const { model } = headings[cell.cellIndex].dataset;
    const { task } = cell.parentElement.dataset;
    return runs.filter(run => run.model === model && run.task === task);
  });

  function showResults(limit) {
    cells.forEach((cell, index) => {
      const group = attempts[index];
      const wins = group.filter(run => run.outcome === "goal_achieved" && run.seconds <= limit * 3600);
      cell.textContent = group.length ? `${wins.length}/${group.length}` : "—";
    });
    hours.textContent = limit === 1 ? "1 hour" : `${limit} hours`;
    for (const button of cutoffs.querySelectorAll("button")) {
      button.setAttribute("aria-pressed", Number(button.value) === limit);
    }
  }

  cutoffs.addEventListener("click", event => {
    if (event.target.matches("button")) showResults(Number(event.target.value));
  });
  showResults(120);
  cutoffs.hidden = false;
  document.querySelector("#hint").hidden = false;
}

enableTimeComparison().catch(error => console.warn("Showing five-day results only.", error));
