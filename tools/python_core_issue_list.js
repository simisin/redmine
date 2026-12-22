// SPDX-License-Identifier: GPL-2.0-or-later
// Native form submission preserves the order of checked fields in the DOM.
const columns = document.getElementById("columns");
const announcement = columns.nextElementSibling;
for (const row of columns.children) {
  const label = row.querySelector("label").textContent;
  for (const [direction, symbol] of [["earlier", "↑"], ["later", "↓"]]) {
    const button = document.createElement("button");
    button.type = "button";
    button.textContent = symbol;
    button.setAttribute("aria-label", "Move " + label + " " + direction);
    button.addEventListener("click", () => {
      const earlier = direction === "earlier";
      const neighbor = earlier ? row.previousElementSibling : row.nextElementSibling;
      if (neighbor) {
        if (earlier) neighbor.before(row);
        else neighbor.after(row);
        button.focus();
      }
      const position = Array.from(columns.children).indexOf(row) + 1;
      announcement.textContent = label + ", position " + position + " of " + columns.children.length;
    });
    row.append(button);
  }
}

const batch = document.querySelector("form.batch");
if (batch) {
  const boxes = [...batch.querySelectorAll('input[name="ids[]"]')];
  const toggle = document.createElement("button");
  toggle.type = "button";
  batch.querySelector("footer").prepend(toggle);
  function refreshSelection() {
    const count = boxes.filter(box => box.checked).length;
    toggle.textContent = count === boxes.length ? "Clear selection" : "Select all on page";
    batch.querySelector("output").textContent = count + " selected";
    batch.querySelector('[type="submit"]').disabled = !count;
  }
  toggle.addEventListener("click", () => {
    const checked = !boxes.every(box => box.checked);
    for (const box of boxes) box.checked = checked;
    refreshSelection();
  });
  batch.addEventListener("change", refreshSelection);
  window.addEventListener("pageshow", refreshSelection);
  refreshSelection();
}
