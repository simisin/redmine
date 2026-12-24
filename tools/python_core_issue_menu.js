// SPDX-License-Identifier: GPL-2.0-or-later
(() => {
  "use strict";
  document.addEventListener("click", async event => {
    const button = event.target.closest("#issue-actions [data-copy-url]");
    if (!button) return;
    const input = button.previousElementSibling;
    try {
      await navigator.clipboard.writeText(input.value);
      button.textContent = "Copied";
    } catch {
      input.select();
      button.textContent = "Copy manually";
    }
  });

  document.addEventListener("submit", async event => {
    const form = event.target;
    if (!form.matches("#issue-actions [data-log-time]")) return;
    event.preventDefault();
    const button = form.querySelector("button");
    if (button.disabled) return;
    button.disabled = true;
    const output = form.querySelector("output");
    output.textContent = "Saving…";
    try {
      const response = await fetch(form.action, {
        method: "POST", mode: "same-origin", redirect: "error", body: new URLSearchParams(new FormData(form))
      });
      if (response.ok) {
        form.reset();
        output.textContent = "Time logged.";
      } else {
        output.textContent = response.status === 422 ? (await response.json()).errors.join(" ") : "Unable to log time.";
      }
    } catch {
      output.textContent = "Check time entries before trying again.";
    } finally {
      button.disabled = false;
    }
  });

  const list = document.querySelector("table .open-menu")?.closest("table");
  if (!list) return;
  const gantt = Boolean(list.closest(".chart"));
  const batch = list.closest("form.batch");
  if (batch) {
    const boxes = [...batch.querySelectorAll('input[name="ids[]"]')];
    const toggle = document.createElement("button");
    toggle.type = "button";
    batch.querySelector("footer").prepend(toggle);
    function refreshSelection() {
      if (gantt) {
        for (const box of boxes) {
          if (box.closest("tr").hidden) box.checked = false;
        }
      }
      const selection = boxes.filter(box => box.checked);
      const count = selection.length;
      toggle.textContent = gantt || count === boxes.length ? "Clear selection" : "Select all on page";
      toggle.disabled = gantt && !count;
      batch.querySelector("output").textContent = gantt ? count + " of 100 selected" : count + " selected";
      if (gantt) {
        for (const box of boxes) box.disabled = !box.checked && count >= 100;
      }
      for (const button of batch.querySelectorAll("[data-action]")) {
        button.disabled = !count || (gantt && count > 100) ||
          selection.some(box => !box.dataset.actions.split(" ").includes(button.dataset.action));
      }
    }
    toggle.addEventListener("click", () => {
      const checked = !gantt && !boxes.every(box => box.checked);
      for (const box of boxes) box.checked = checked;
      refreshSelection();
    });
    batch.addEventListener("change", refreshSelection);
    if (gantt) list.addEventListener("treechange", refreshSelection);
    window.addEventListener("pageshow", refreshSelection);
    refreshSelection();
  }
  if (!window.HTMLDialogElement) return;
  const dialog = document.createElement("dialog");
  const time = list.hasAttribute("data-time-entries");
  dialog.id = time ? "time-dialog" : "issue-dialog";
  dialog.setAttribute("aria-label", time ? "Time entry actions" : "Issue actions");
  const close = document.createElement("button");
  close.type = "button";
  close.textContent = "Close";
  close.addEventListener("click", () => dialog.close());
  if (gantt) {
    dialog.addEventListener("click", event => {
      if (event.target !== dialog) return;
      const rect = dialog.getBoundingClientRect();
      if (event.clientX < rect.left || event.clientX > rect.right ||
          event.clientY < rect.top || event.clientY > rect.bottom) dialog.close();
    });
  }
  document.body.append(dialog);

  async function openMenu(url) {
    if (dialog.open) return;
    const message = document.createElement("p");
    message.setAttribute("role", "status");
    message.textContent = "Loading actions…";
    dialog.replaceChildren(close, message);
    dialog.showModal();
    const picker = time || gantt ? null : document.querySelector(".picker");
    for (const input of picker?.querySelectorAll('input[name="c[]"]') || []) {
      if (input.checked || input.type === "hidden") url.searchParams.append("c[]", input.value);
    }
    try {
      const response = await fetch(url, {mode: "same-origin", redirect: "error"});
      if (!response.ok) throw new Error();
      const page = new DOMParser().parseFromString(await response.text(), "text/html");
      const actions = page.getElementById(time ? "time-actions" : "issue-actions");
      if (!actions) throw new Error();
      message.replaceWith(actions);
    } catch {
      message.textContent = "Cannot load actions. Refresh the list and check your selection.";
    }
  }

  batch?.addEventListener("submit", event => {
    if (event.submitter?.dataset.action !== "menu") return;
    event.preventDefault();
    const url = new URL(batch.action);
    url.search = new URLSearchParams(new FormData(batch, event.submitter));
    openMenu(url);
  });

  function showRow(event) {
    const row = event.target.closest(gantt ? "tr[id]" : "tr.ticket, tr.time-entry");
    if (!row) return;
    event.preventDefault();
    const box = row.querySelector('input[name="ids[]"]');
    if (!box) return openMenu(new URL(row.querySelector(".open-menu").href));
    if (!box.checked) {
      for (const other of batch.querySelectorAll('input[name="ids[]"]')) other.checked = other === box;
      box.dispatchEvent(new Event("change", {bubbles: true}));
    }
    batch.requestSubmit(batch.querySelector('[data-action="menu"]'));
  }
  list.addEventListener("contextmenu", showRow);
  list.addEventListener("keydown", event => {
    if (event.key === "ContextMenu" || (event.shiftKey && event.key === "F10")) showRow(event);
  });
  list.addEventListener("click", event => {
    if (event.target.closest(".open-menu") && !event.ctrlKey && !event.metaKey && !event.shiftKey) showRow(event);
  });
})();
