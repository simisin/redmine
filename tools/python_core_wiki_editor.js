// SPDX-License-Identifier: GPL-2.0-or-later
(() => {
  "use strict";
  const form = document.getElementById("wiki_form");
  const text = document.getElementById("content_text");
  const preview = document.getElementById("preview");
  const message = document.getElementById("message");
  const files = document.getElementById("files");
  const parent = form.elements.parent_id;
  const originalParent = parent?.value;
  const staged = new WeakMap();
  const page = form.dataset.page;
  let busy = false;

  function refresh() {
    const size = new TextEncoder().encode(text.value).length;
    document.getElementById("size").textContent = size + " / 49152 bytes";
    preview.hidden = true;
  }
  refresh();
  form.addEventListener("input", refresh);

  const insert = document.getElementById("insert_code");
  if (insert) {
    insert.disabled = false;
    insert.addEventListener("click", () => {
      const start = text.selectionStart;
      const end = text.selectionEnd;
      const selected = text.value.slice(start, end);
      let width = 3;
      for (const run of selected.matchAll(/`+/g)) {
        width = Math.max(width, run[0].length + 1);
      }
      const fence = "`".repeat(width);
      const language = document.getElementById("code_language").value;
      const before = start && text.value[start - 1] !== "\n" ? "\n" : "";
      const after = end < text.value.length && text.value[end] !== "\n" ? "\n" : "";
      const opening = before + fence + language + "\n";
      const closing = (selected.endsWith("\n") ? "" : "\n") + fence + after;
      text.setRangeText(opening + selected + closing, start, end);
      text.setSelectionRange(start + opening.length, end + opening.length);
      text.focus();
      text.dispatchEvent(new Event("input", {bubbles: true}));
    });
  }

  async function send(path, content, token, type = "application/json") {
    const headers = {"Content-Type": type};
    if (token) headers["X-CSRF-Token"] = token;
    const response = await fetch(path, {
      method: "POST", mode: "same-origin", credentials: "same-origin", redirect: "error",
      headers, body: content
    });
    if (!response.ok) {
      const details = {
        400: "Check the page size and attachment selection.",
        401: "Sign in again before saving.",
        403: "You no longer have permission for this action.",
        404: "The page or section is no longer available.",
        409: "The page changed. Copy your draft before opening the latest version.",
        422: "Check the content, parent and attachments.",
        503: "The editor service is unavailable. Try again later."
      };
      throw new Error(details[response.status] || "Request failed. Your draft is still here.");
    }
    return response;
  }

  async function submit(save) {
    if (busy) return;
    busy = true;
    message.textContent = save ? "Saving…" : "Preparing preview…";
    const controls = Array.from(form.elements).filter(control => control.tagName !== "FIELDSET");
    const attrs = {text: text.value, comments: form.elements.comments.value};
    const removed = Array.from(form.querySelectorAll("input[name=remove]:checked"), input => input.value);
    if (removed.length) attrs.deleted_attachment_ids = removed;
    const uploads = Array.from(files?.files || []);
    const payload = {wiki_page: attrs};
    if (save) {
      attrs.page_id = form.dataset.id === "0" ? 0 : form.dataset.id;
      attrs.version = form.dataset.version === "0" ? 0 : form.dataset.version;
      if (parent && (!attrs.page_id || parent.value !== originalParent)) {
        attrs.parent_id = parent.value;
      }
      if (form.elements.section) {
        payload.section = form.elements.section.value;
        payload.section_hash = form.elements.section_hash.value;
      }
    }
    controls.forEach(control => { control.disabled = true; });
    try {
      for (const file of uploads) {
        if (!staged.has(file)) {
          const query = new URLSearchParams({filename: file.name, content_type: file.type});
          const endpoint = form.dataset.uploadToken ? page + "/uploads" : "/uploads.json";
          const result = await send(endpoint + "?" + query, file, form.dataset.uploadToken, "application/octet-stream");
          staged.set(file, (await result.json()).upload.token);
        }
      }
      if (uploads.length) attrs.uploads = uploads.map(file => ({token: staged.get(file)}));
      const token = save ? form.dataset.saveToken : form.dataset.previewToken;
      const result = await send(page + (save ? "/edit" : "/preview"), JSON.stringify(payload), token);
      if (save) {
        // Finish reading the creation response before navigating away.
        await result.arrayBuffer();
        window.location.assign(page + (payload.section ? "#section-" + payload.section : ""));
      } else {
        preview.innerHTML = await result.text();
        preview.hidden = false;
        message.textContent = "Preview ready. Changes are unsaved.";
        preview.scrollIntoView({block: "nearest"});
      }
    } catch (error) {
      message.textContent = error.message;
    } finally {
      controls.forEach(control => { control.disabled = false; });
      busy = false;
    }
  }

  const previewButton = document.getElementById("show_preview");
  previewButton.addEventListener("click", () => submit(false));
  form.addEventListener("submit", event => {
    event.preventDefault();
    submit(true);
  });
  previewButton.disabled = false;
  form.querySelector("button[type=submit]").disabled = false;
})();
