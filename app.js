async function loadLeaderboard() {
  const tbody = document.querySelector("#leaderboard tbody");
  try {
    const resp = await fetch("./leaderboard.json");
    if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
    const rows = await resp.json();
    tbody.innerHTML = rows
      .map(
        (r) => `<tr>
          <td><strong>${r.model}</strong></td>
          <td>${(r.kill_rate * 100).toFixed(1)}% [${(r.ci_low * 100).toFixed(1)}, ${(r.ci_high * 100).toFixed(1)}]</td>
          <td>${(r.line_coverage * 100).toFixed(1)}%</td>
          <td>${(r.validity_rate * 100).toFixed(1)}%</td>
          <td>${r.contamination_did !== null ? `${(r.contamination_did * 100).toFixed(1)} pp` : "&mdash;"}</td>
          <td>$${r.cost_per_100_tasks_usd.toFixed(2)}</td>
        </tr>`
      )
      .join("");
  } catch {
    tbody.innerHTML = `<tr><td colspan="6">Leaderboard data will populate after <code>mb export</code>.</td></tr>`;
  }
}
loadLeaderboard();
