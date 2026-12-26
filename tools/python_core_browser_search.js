// SPDX-License-Identifier: GPL-2.0-or-later
(() => {
  "use strict";
  const input = document.getElementById("q");
  const list = document.getElementById("suggestions");
  const scope = input.form.elements.scope;
  const opened = input.form.elements.open_issues;
  let timer, request, active = -1, composing = false;

  function clear() {
    clearTimeout(timer);
    request?.abort();
    request = null;
    active = -1;
    list.hidden = true;
    list.replaceChildren();
    input.setAttribute("aria-expanded", "false");
    input.removeAttribute("aria-activedescendant");
  }

  function choose(option) {
    const start = Number(option.dataset.start);
    const end = Number(option.dataset.end);
    const text = option.dataset.text;
    clear();
    input.focus();
    input.setRangeText(text, start, end, "end");
  }

  function suggest() {
    clear();
    if (composing || input.selectionStart !== input.selectionEnd) return;
    const end = input.selectionStart;
    const value = input.value;
    const token = value.slice(0, end).match(/(?:^|\s)(##?|\[\[)([^\s#\[\]]*)$/u);
    if (!token || (end < value.length && !/\s/u.test(value[end]))) return;
    const [, prefix, term] = token;
    const wiki = prefix === "[[";
    if ((wiki ? input.dataset.wiki : input.dataset.issues) !== "1") return;
    const start = end - prefix.length - term.length;
    const params = new URLSearchParams({q: term});
    if (input.dataset.project) params.set("project_id", input.dataset.project);
    if (!wiki) {
      params.set("scope", scope.value === "subprojects" ? "descendants" : scope.value);
      if (opened.checked) params.set("status", "o");
    }
    const url = (wiki ? "/wiki_pages" : "/issues") + "/auto_complete?" + params;
    const controller = new AbortController();
    request = controller;
    timer = setTimeout(async () => {
      try {
        const response = await fetch(url, {signal: controller.signal, mode: "same-origin",
          cache: "no-store", redirect: "error", referrerPolicy: "no-referrer"});
        if (!response.ok) return;
        const items = await response.json();
        if (request !== controller || document.activeElement !== input || input.value !== value ||
            input.selectionStart !== end || input.selectionEnd !== end) return;
        for (const item of items) {
          if (!wiki && !Number.isSafeInteger(item.value)) continue;
          const text = prefix + item.value + (wiki ? "]]" : "");
          if (value.length - end + start + text.length > input.maxLength) continue;
          const option = document.createElement("div");
          option.id = "suggestion-" + list.childElementCount;
          option.setAttribute("role", "option");
          option.setAttribute("aria-selected", "false");
          option.dataset.start = start;
          option.dataset.end = end;
          option.dataset.text = text;
          option.textContent = item.label;
          list.append(option);
        }
        list.hidden = !list.childElementCount;
        input.setAttribute("aria-expanded", String(!list.hidden));
      } catch {
        // A failed suggestion request must not interrupt normal search submission.
        if (request === controller) clear();
      }
    }, 200);
  }

  input.addEventListener("input", suggest);
  input.addEventListener("compositionstart", () => { composing = true; clear(); });
  input.addEventListener("compositionend", () => { composing = false; suggest(); });
  input.addEventListener("blur", clear);
  input.addEventListener("click", suggest);
  input.form.addEventListener("change", clear);
  input.form.addEventListener("submit", clear);
  window.addEventListener("pagehide", clear);
  list.addEventListener("mousedown", event => event.preventDefault());
  list.addEventListener("click", event => {
    const item = event.target.closest('[role="option"]');
    if (item) choose(item);
  });
  input.addEventListener("keydown", event => {
    if (composing || event.isComposing) return;
    if (["ArrowLeft", "ArrowRight", "Home", "End"].includes(event.key)) return clear();
    if (event.key === "Escape" && request) {
      event.preventDefault();
      clear();
      return;
    }
    if (list.hidden) return;
    const items = list.children;
    if (event.key === "Enter" && active !== -1) {
      event.preventDefault();
      choose(items[active]);
    } else if (event.key === "ArrowDown" || event.key === "ArrowUp") {
      event.preventDefault();
      if (active !== -1) items[active].setAttribute("aria-selected", "false");
      if (event.key === "ArrowDown") active = (active + 1) % items.length;
      else active = active <= 0 ? items.length - 1 : active - 1;
      items[active].setAttribute("aria-selected", "true");
      input.setAttribute("aria-activedescendant", items[active].id);
      items[active].scrollIntoView({block: "nearest"});
    }
  });
})();
