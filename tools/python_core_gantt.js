// SPDX-License-Identifier: GPL-2.0-or-later
// The links remain usable without JavaScript. Measure the actual row heights
// so that wrapped labels and sticky columns do not change the endpoints.
const canvas = document.currentScript.parentElement;
const table = canvas.querySelector("table");
const overlay = canvas.querySelector(".arrows");
const choice = document.querySelector("select[name=draw_relations]");

function connector(source, target, width, kind) {
  const gap = kind === "blocks" ? 16 : 20;
  const direction = Math.sign(target.y - source.y);
  const x = source.right, y = source.y, end = target.left, bottom = target.y;
  const out = Math.min(width - 2, x + gap);
  const into = Math.max(2, end - gap);
  const bend = y + direction * (source.height / 2 + 9);
  let route = `M ${x} ${y}`;
  if (x + gap < end - gap) {
    route += ` H ${out} V ${bottom}`;
  } else {
    // Leave the bar vertically if the right edge is clipped.
    if (out - x >= 4) route += ` H ${out}`;
    else route = `M ${x - Math.min(5, source.width / 2)} ${y + direction * source.height / 2}`;
    route += ` V ${bend}`;
    if (end < 10) {
      // Point into the top or bottom when a left-facing margin is unavailable.
      const tipX = end + Math.min(5, target.width / 2);
      const tipY = bottom - direction * target.height / 2;
      const wing = Math.min(tipX, 4);
      return route + ` H ${tipX} V ${tipY} m ${-wing} ${-6 * direction} l ${wing} ${6 * direction} l 4 ${-6 * direction}`;
    }
    route += ` H ${into} V ${bottom}`;
  }
  return route + ` H ${end} m -6 -4 l 6 4 l -6 4`;
}

function draw() {
  overlay.replaceChildren();
  if (choice.value === "0") return;
  const box = overlay.getBoundingClientRect();
  const bars = new Map();
  for (const bar of table.querySelectorAll("tr[id] .bar")) {
    const rect = bar.getBoundingClientRect();
    bars.set("#" + bar.closest("tr").id, {
      left: rect.left - box.left, right: rect.right - box.left,
      y: rect.top - box.top + rect.height / 2, width: rect.width, height: rect.height
    });
  }
  const paths = document.createDocumentFragment();
  for (const link of table.querySelectorAll("a[data-relation]")) {
    const source = bars.get("#" + link.closest("tr").id);
    const target = bars.get(link.hash);
    if (!source || !target || source === target) continue;
    const path = document.createElementNS("http://www.w3.org/2000/svg", "path");
    path.setAttribute("class", link.dataset.relation);
    path.setAttribute("d", connector(source, target, box.width, link.dataset.relation));
    paths.append(path);
  }
  overlay.append(paths);
}

choice.addEventListener("change", () => {
  draw();
  for (const link of document.querySelectorAll('nav[aria-label="Timeline"] a')) {
    const url = new URL(link.href);
    url.searchParams.set("draw_relations", choice.value);
    link.href = url.href;
  }
});
new ResizeObserver(draw).observe(table);
