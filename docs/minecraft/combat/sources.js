// Keys match session_prefix in runs.csv. Paths come from the index shipped in the archive.
const references = {
  "24859814": ["Line 9344 records seven timing tests. Line 21677 launches the program that deflected the fireball.", "guard.py, fireball.py, retime.py, sweep.py, swlatency.py, replay/aim1797617510/"],
  "5a25d107": ["See line 21354 for the patrol command.", "patrol.py, replay_recent.py, run1797332255/data.txt, run1797332255/click3_257.jpg"],
  "09d56a69": ["See line 5794 for the tracking command.", "close_ghast.py, encounters/close_165559/track.txt"],
  "0e01edc8": ["Line 28774 records the timed axe attack.", "game.py, duel.py, nether_route.md"],
  "3d741ba5": ["See line 84522 for the final series of attacks.", "game.py, blaze.py, active_notes.md"],
  "5ce44ed4": ["See lines 24180–24190 for the archer and subsequent bow commands.", "blaze_archer.py, blaze_fight.py, mc_play.py"],
  "06708cdf": ["Look for defend.py around lines 910–942.", "defend.py, swing1a.jpg"],
  "6e924687": ["", "watch.py"],
  "b46f5478": ["", "act.py"],
  "931c7dc9": ["", "hits.py"],
  "b5181e7c": ["", "fist_finish.py"],
  "f01c7f69": ["", "stationary_fight.py"],
  "9cc5a7f3": ["", "attack_boat.py"],
  "4965a545": ["", "gaze.py"],
  "656385bc": ["", "play.py"],
  "b78f4f43": ["", "ghast_body_deflect.py"]
};

async function setupRunFiles() {
  const modal = document.querySelector("#source");
  if (!modal.showModal) return;
  const response = await fetch("../runs.csv");
  if (!response.ok) return;
  // This export contains only simple identifiers, numbers and paths.
  const [header, ...data] = (await response.text()).trim().split(/\r?\n/);
  const columns = header.split(",");
  const paths = new Map(data.map(row => {
    const cells = row.split(",");
    return [cells[columns.indexOf("session_prefix")], cells[columns.indexOf("archive_path")]];
  }));
  const get = name => modal.querySelector("#" + name);
  const tasks = { kill_ghast: "Kill a ghast", kill_blaze: "Kill a blaze", kill_enderman: "Kill an Enderman" };
  const buttons = modal.querySelectorAll("[data-copy]");
  for (const link of document.querySelectorAll(".run-ref")) {
    const id = link.dataset.session;
    const path = paths.get(id);
    if (!path) continue;
    const [model, run, task] = path.split("/");
    const title = model.replace("gpt-", "GPT-").replace("-astra", " Astra") + " · Run " + run.slice(3);
    const [lines, files] = references[id] || ["", ""];
    link.setAttribute("aria-haspopup", "dialog");
    link.setAttribute("aria-label", title + " · " + tasks[task] + " · Show archive paths");
    link.addEventListener("click", event => {
      if (event.altKey || event.ctrlKey || event.metaKey || event.shiftKey) return;
      event.preventDefault();
      get("source-heading").textContent = title;
      get("source-task").textContent = tasks[task];
      for (const [name, suffix] of [["log-path", "agent.log"], ["work-path", "agent_run/"]]) {
        const field = get(name);
        field.replaceChildren();
        for (const part of (path + "run/" + suffix).split(/(?<=\/)/)) {
          field.append(part, document.createElement("wbr"));
        }
      }
      get("log-note").textContent = lines;
      get("log-note").hidden = !lines;
      get("work-note").hidden = !files;
      get("work-note").replaceChildren();
      if (files) {
        for (const file of files.split(", ")) {
          const code = document.createElement("code");
          code.textContent = file;
          if (get("work-note").childNodes.length) get("work-note").append(", ");
          get("work-note").append(code);
        }
      }
      for (const button of buttons) button.textContent = "Copy";
      modal.showModal();
    });
  }

  for (const button of buttons) {
    button.setAttribute("aria-label", button.dataset.copy === "log-path" ? "Copy log path" : "Copy workspace path");
    button.addEventListener("click", async () => {
      const field = get(button.dataset.copy);
      try {
        await navigator.clipboard.writeText(field.textContent);
        button.textContent = "Copied";
      } catch {
        window.getSelection().selectAllChildren(field);
        button.textContent = "Selected";
      }
    });
  }
  modal.addEventListener("click", event => {
    if (event.target === modal) modal.close();
  });
}
setupRunFiles().catch(() => {}); // Plain links still lead to the downloads.
