// SPDX-License-Identifier: GPL-2.0-or-later
// The links remain usable without JavaScript. Measure the actual row heights
// so that wrapped labels and sticky columns do not change the endpoints.
const canvas = document.currentScript.parentElement;
const table = canvas.querySelector("table");
const overlay = canvas.querySelector(".arrows");
const relations = document.querySelector("select[name=draw_relations]");
const progress = document.querySelector("select[name=draw_progress_line]");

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

function drawProgress(box) {
  const today = parseFloat(table.style.getPropertyValue("--today"));
  if (!Number.isFinite(today)) return;
  let route = `M ${today} ${table.tBodies[0].getBoundingClientRect().top - box.top}`;
  let previous = null;
  for (const marker of table.querySelectorAll("tr:not([hidden]) [data-progress]")) {
    const cell = marker.closest("td");
    const rect = cell.getBoundingClientRect();
    const kind = marker.dataset.progress;
    if (kind === "left" || kind === "right") {
      // Break the path where progress falls outside the visible window.
      const edge = kind === "left" ? 0 : box.width;
      if (kind !== previous) route += ` L ${edge} ${rect.top - box.top}`;
      route += ` M ${edge} ${rect.bottom - box.top}`;
    } else {
      let x = today;
      if (kind === "done") x = cell.querySelector(".done").getBoundingClientRect().right - box.left;
      if (kind === "start") {
        const bar = cell.querySelector(".bar");
        if (bar) x = Math.min(today, bar.getBoundingClientRect().left - box.left);
      }
      route += ` L ${x} ${rect.top - box.top + rect.height / 2}`;
    }
    previous = kind;
  }
  const path = document.createElementNS("http://www.w3.org/2000/svg", "path");
  path.setAttribute("class", "progress");
  path.setAttribute("d", route);
  overlay.append(path);
}

function draw() {
  if (!overlay) return;
  overlay.replaceChildren();
  const box = overlay.getBoundingClientRect();
  if (progress.value === "1") drawProgress(box);
  if (relations.value === "0") return;
  const bars = new Map();
  for (const bar of table.querySelectorAll("tr[id]:not([hidden]) .bar")) {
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

for (const choice of [relations, progress]) {
  choice.addEventListener("change", () => {
    draw();
    const key = document.querySelector(".progress-key");
    if (key) key.hidden = progress.value === "0";
    for (const link of document.querySelectorAll('nav[aria-label="Timeline"] a')) {
      const url = new URL(link.href);
      url.searchParams.set(choice.name, choice.value);
      link.href = url.href;
    }
  });
}
function makeTree() {
  table.classList.add("tree");
  const rows = Array.from(table.tBodies[0].rows);
  const levels = rows.map(row => Number(row.cells[0].dataset.level));
  const parents = [];
  const buttons = new Map();
  // Track parents by row, as shared versions may occur under multiple projects.
  const stack = [];
  rows.forEach((row, index) => {
    stack.length = levels[index];
    parents[index] = stack.at(-1);
    stack.push(index);
    if (!(levels[index + 1] > levels[index])) return;
    const subject = row.cells[0].firstElementChild;
    const button = document.createElement("button");
    button.type = "button";
    button.className = "expand";
    button.textContent = "›";
    button.setAttribute("aria-expanded", "true");
    button.setAttribute("aria-label", "Toggle " + subject.firstChild.textContent);
    button.addEventListener("click", () => {
      button.setAttribute("aria-expanded", String(button.getAttribute("aria-expanded") !== "true"));
      update();
    });
    buttons.set(index, button);
    subject.prepend(button);
  });

  function update() {
    rows.forEach((row, index) => {
      const parent = parents[index];
      row.hidden = parent !== undefined &&
        (rows[parent].hidden || buttons.get(parent).getAttribute("aria-expanded") === "false");
    });
    table.dispatchEvent(new Event("treechange"));
    draw();
  }

  function reveal(hash) {
    if (!/^#issue-[0-9]+$/.test(hash)) return;
    const target = document.getElementById(hash.slice(1));
    if (!target?.hidden) return;
    let index = parents[rows.indexOf(target)];
    while (index !== undefined) {
      buttons.get(index).setAttribute("aria-expanded", "true");
      index = parents[index];
    }
    update();
    target.scrollIntoView({block: "center"});
  }
  for (const link of table.querySelectorAll("a[data-relation]")) {
    link.addEventListener("click", () => reveal(link.hash));
  }
  window.addEventListener("hashchange", () => reveal(location.hash));
}

function resizableColumns() {
  const region = canvas.parentElement;
  const mobile = matchMedia("(max-width:42rem)");
  const headers = Array.from(table.querySelectorAll("thead th[data-column]"));
  const cols = table.querySelectorAll("col");
  const widths = [];
  const maximum = 2000;

  function layout() {
    const extras = widths.slice(1).reduce((sum, width) => sum + width, 0);
    canvas.style.setProperty("--extras", extras + "px");
    canvas.classList.toggle("wide", !mobile.matches && widths[0] > region.clientWidth * 0.6);
  }

  headers.forEach((header, index) => {
    const minimum = index ? 20 : 100;
    const key = "redmine-gantt-column-width:" + header.dataset.column;
    const handle = document.createElement("span");
    handle.className = "resize";
    handle.tabIndex = 0;
    handle.setAttribute("role", "separator");
    handle.setAttribute("aria-orientation", "vertical");
    handle.setAttribute("aria-label", "Resize " + header.textContent);
    handle.setAttribute("aria-valuemin", minimum);
    handle.setAttribute("aria-valuemax", maximum);
    header.append(handle);

    function resize(value) {
      const width = Math.min(maximum, Math.max(minimum, Math.round(value)));
      widths[index] = width;
      handle.setAttribute("aria-valuenow", width);
      if (index) cols[index].style.width = width + "px";
      else canvas.style.setProperty("--label", width + "px");
      layout();
    }

    function save() {
      try { localStorage.setItem(key, String(widths[index])); } catch { /* Optional storage. */ }
    }

    function restore() {
      let stored;
      try { stored = localStorage.getItem(key); } catch { /* Optional storage. */ }
      if (!mobile.matches && /^[0-9]{1,4}$/.test(stored) && +stored >= minimum && +stored <= maximum) {
        resize(+stored);
      } else if (index) {
        resize(160);
      } else {
        canvas.style.removeProperty("--label");
        widths[index] = Math.round(header.getBoundingClientRect().width);
        handle.setAttribute("aria-valuenow", widths[index]);
        layout();
      }
    }

    function fit() {
      const cells = [header, ...Array.from(table.tBodies[0].rows)
        .filter(row => !row.hidden && (!index || row.id)).map(row => row.cells[index])];
      resize(minimum);
      for (const cell of cells) cell.classList.add("measure");
      const width = Math.max(...cells.map(cell => {
        if (index || cell === header) return cell.scrollWidth;
        // The indent grows with the fitted column. Reserve that share of the final width.
        const indent = parseFloat(cell.firstElementChild.style.marginLeft) / 100;
        return cell.firstElementChild.scrollWidth / (1 - indent);
      }));
      for (const cell of cells) cell.classList.remove("measure");
      resize(width + 16);
      save();
    }

    let drag;
    handle.addEventListener("pointerdown", event => {
      if (event.button !== 0 || !event.isPrimary) return;
      handle.setPointerCapture(event.pointerId);
      drag = {x: event.clientX, width: header.getBoundingClientRect().width};
    });
    handle.addEventListener("pointermove", event => {
      if (drag && handle.hasPointerCapture(event.pointerId)) resize(drag.width + event.clientX - drag.x);
    });
    handle.addEventListener("lostpointercapture", () => {
      if (drag) save();
      drag = null;
    });
    handle.addEventListener("dblclick", fit);
    handle.addEventListener("keydown", event => {
      if (event.key === "Enter") return fit();
      if (!["ArrowLeft", "ArrowRight"].includes(event.key)) return;
      event.preventDefault();
      resize(header.getBoundingClientRect().width + (event.key === "ArrowLeft" ? -10 : 10));
      save();
    });
    mobile.addEventListener("change", restore);
    restore();
  });
  new ResizeObserver(layout).observe(region);
}

function issuePreviews() {
  let active, anchor, position;
  function hide() {
    if (active) active.hidden = true;
    active = null;
  }
  function show(event) {
    const target = event.target.closest(".bar, a[aria-describedby]");
    if (!target || target.contains(event.relatedTarget)) return;
    const subject = target.closest("tr").querySelector("a[aria-describedby]");
    if (!subject) return;
    hide();
    active = document.getElementById(subject.getAttribute("aria-describedby"));
    if (!active) return;
    active.hidden = false;
    anchor = target;
    const rect = target.getBoundingClientRect();
    position = rect;
    const x = event.type === "focusin" ? rect.left : event.clientX;
    const y = rect.bottom + 8 + active.offsetHeight <= window.innerHeight
      ? rect.bottom + 8 : rect.top - active.offsetHeight - 8;
    active.style.left = Math.max(8, Math.min(x, window.innerWidth - active.offsetWidth - 8)) + "px";
    active.style.top = Math.max(8, y) + "px";
  }
  table.addEventListener("pointerover", show);
  table.addEventListener("pointerout", event => {
    const target = event.target.closest(".bar, a[aria-describedby]");
    if (target && !target.contains(event.relatedTarget)) hide();
  });
  table.addEventListener("focusin", show);
  for (const name of ["focusout", "treechange", "contextmenu", "click"]) table.addEventListener(name, hide);
  document.addEventListener("keydown", event => {
    if (event.key === "Escape" || event.key === "ContextMenu" || event.key === "F10") hide();
  });
  window.addEventListener("resize", hide);
  // A pending scroll event can follow pointerover at the new coordinates.
  window.addEventListener("scroll", () => {
    if (!active) return;
    const rect = anchor.getBoundingClientRect();
    if (rect.left !== position.left || rect.top !== position.top) hide();
  }, true);
}

makeTree();
issuePreviews();
resizableColumns();
new ResizeObserver(draw).observe(table);
