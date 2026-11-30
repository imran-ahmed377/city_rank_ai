/* Rankings page interactivity: re-score cities when the priority sliders move,
 * and one-click presets ("Balanced", "Big-city life", "Quiet & affordable") that
 * set all sliders at once (defined in catalog.PRESETS).
 *
 * The overall-score formula here MUST match score_overall() in
 * city_rank/scoring.py: a weighted average of the category scores the city
 * has data for, with weights re-normalised over those categories.
 */
(function () {
  "use strict";

  // ---- Read the page data embedded by the template ---------------------------
  const data = JSON.parse(document.getElementById("rank-data").textContent);
  const categories = data.categories;                      // [{key, label, default_weight}, ...]
  const rowsBySlug = Object.fromEntries(data.rows.map((r) => [r.slug, r]));
  const tbody = document.querySelector("#rank-table tbody");
  const sliders = Array.from(document.querySelectorAll("input[data-category]"));
  const stateLabel = document.getElementById("weights-state");
  const presets = data.presets;                            // [{key, label, weights}, ...]
  const presetButtons = Array.from(document.querySelectorAll("button[data-preset]"));
  // "v2": the default weights changed on 2026-11-30 (amenities 1 -> 4). A new key
  // makes returning visitors start from the new defaults instead of old saved ones.
  const STORAGE_KEY = "city-rank-weights-v2";

  // ---- Weighted average with per-city re-normalisation -----------------------
  function overallScore(scores, weights) {
    let sum = 0;
    let used = 0;
    for (const c of categories) {
      const w = weights[c.key] || 0;
      const s = scores[c.key];
      if (w > 0 && s !== null && s !== undefined) {
        sum += s * w;
        used += w;
      }
    }
    return used > 0 ? sum / used : null;
  }

  function currentWeights() {
    return Object.fromEntries(sliders.map((s) => [s.dataset.category, Number(s.value)]));
  }

  // The preset whose weights match exactly, or null for custom weights.
  function matchingPreset(weights) {
    return presets.find((p) => categories.every((c) => weights[c.key] === p.weights[c.key])) || null;
  }

  // Move every slider to a preset's weights.
  function applyPreset(preset) {
    for (const c of categories) document.getElementById("w-" + c.key).value = preset.weights[c.key];
  }

  // ---- Update the "x% of score" labels next to each slider -------------------
  function updateShareLabels(weights) {
    const total = Object.values(weights).reduce((a, b) => a + b, 0);
    for (const c of categories) {
      const share = total > 0 ? Math.round((weights[c.key] / total) * 100) : 0;
      document.getElementById("o-" + c.key).textContent = share + "%";
    }
  }

  // ---- Re-score, re-sort and re-number the table rows -------------------------
  function render() {
    const weights = currentWeights();
    updateShareLabels(weights);
    // Show which preset is active (pressed button + label), or "Custom weights".
    const active = matchingPreset(weights);
    stateLabel.textContent = active ? active.label + " weights" : "Custom weights";
    presetButtons.forEach((b) => b.setAttribute("aria-pressed", String(!!active && b.dataset.preset === active.key)));

    // Compute each row's new overall score.
    const rows = Array.from(tbody.querySelectorAll("tr")).map((tr) => ({
      tr,
      score: overallScore(rowsBySlug[tr.dataset.slug].scores, weights),
    }));

    // Best first; cities without any score go last.
    rows.sort((a, b) => (b.score ?? -1) - (a.score ?? -1));

    rows.forEach((row) => {
      // "min" ranking like the Python side: ties share the better rank.
      const rank = row.score === null ? "—" : 1 + rows.filter((o) => o.score !== null && o.score > row.score + 1e-9).length;
      row.tr.querySelector(".rank-cell").textContent = rank;
      row.tr.querySelector(".bar-fill").style.width = (row.score ?? 0).toFixed(1) + "%";
      row.tr.querySelector(".bar-value").textContent = row.score === null ? "—" : Math.round(row.score);
      tbody.appendChild(row.tr); // moving an existing node re-orders it
    });

    // Point the "Compare the top 3" link at the current top 3 (it follows the sliders).
    const compareLink = document.getElementById("compare-top");
    if (compareLink) compareLink.href = "compare.html#" + rows.slice(0, 3).map((r) => r.tr.dataset.slug).join(",");

    // Remember the visitor's weights in this browser (optional convenience).
    try { localStorage.setItem(STORAGE_KEY, JSON.stringify(weights)); } catch (e) { /* storage blocked */ }
  }

  // ---- Restore saved weights, then wire up events ------------------------------
  try {
    const saved = JSON.parse(localStorage.getItem(STORAGE_KEY) || "null");
    if (saved) sliders.forEach((s) => { if (s.dataset.category in saved) s.value = saved[s.dataset.category]; });
  } catch (e) { /* ignore unreadable storage */ }

  sliders.forEach((s) => s.addEventListener("input", render));
  presetButtons.forEach((button) => button.addEventListener("click", () => {
    applyPreset(presets.find((p) => p.key === button.dataset.preset));
    render();
  }));

  render();
})();
