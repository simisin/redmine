// SPDX-License-Identifier: GPL-2.0-or-later
(() => {
  "use strict";
  const form = document.getElementById("issue-form");
  const issue = "/issues/" + form.dataset.issue;
  const message = form.querySelector("#message");
  const files = form.querySelector("#files");
  const buttons = Array.from(form.querySelectorAll("[data-preview]"));
  const controls = Array.from(form.elements).filter(control => control.tagName !== "FIELDSET");
  const staged = new WeakMap();
  const value = control => control.type === "checkbox" ? control.checked : control.value;
  const initial = new Map(controls.map(control => [control, value(control)]));
  let busy = false;

  async function send(path, body, type = "application/json") {
    const response = await fetch(path, {
      method: "POST", mode: "same-origin", credentials: "same-origin", redirect: "error",
      headers: {"Content-Type": type}, body
    });
    if (response.ok) return response;
    if (response.status === 422) {
      const data = await response.json();
      throw new Error(data.errors.join(" ") || "Check the fields and attachments.");
    }
    const errors = {
      400: "Check the text size, attachments and field values.",
      401: "Sign in again before saving.",
      403: "Permission denied. Check the selected fields and workflow.",
      404: "This issue is no longer available.",
      409: "The issue changed. Copy your draft before opening the latest version.",
      503: "The editor is unavailable. Try again later."
    };
    throw new Error(errors[response.status] || "Request failed. Your draft is still here.");
  }

  function changes() {
    const attrs = {lock_version: form.elements["issue[lock_version]"].value};
    for (const control of controls) {
      const key = /^issue\[([a-z_]+)\]$/.exec(control.name);
      if (!key || value(control) === initial.get(control)) continue;
      attrs[key[1]] = value(control);
    }
    const payload = {issue: attrs};
    const time = {};
    for (const key of ["hours", "activity_id", "comments"]) {
      const text = form.elements["time_entry[" + key + "]"]?.value;
      if (text) time[key] = text;
    }
    if (time.hours || time.comments) payload.time_entry = time;
    return payload;
  }

  const encoder = new TextEncoder();
  function updateSizes() {
    for (const node of form.querySelectorAll("[data-size]")) {
      const control = form.elements["issue[" + node.dataset.size + "]"];
      const size = encoder.encode(control.value).length;
      const changed = initial.get(control) !== control.value;
      node.textContent = size + " bytes · 8192 bytes per edited field";
      control.setCustomValidity(changed && size > 8192 ? "Shorten this field to 8192 bytes before saving." : "");
    }
  }

  function clearPreviews() {
    form.querySelectorAll(".preview").forEach(node => {
      node.hidden = true;
      node.replaceChildren();
    });
  }

  async function submit(field) {
    if (busy) return;
    message.classList.remove("error");
    const payload = field ? {text: form.elements["issue[" + field + "]"].value} : changes();
    const attrs = field ? payload : payload.issue;
    const removed = form.querySelectorAll('input[name="issue[deleted_attachment_ids][]"]:checked');
    if (removed.length) attrs.deleted_attachment_ids = Array.from(removed, node => node.value);
    const uploads = Array.from(files?.files || []);
    if (!field && !uploads.length && Object.keys(attrs).length === 1 && !payload.time_entry) {
      message.textContent = "No changes to save.";
      return;
    }
    busy = true;
    message.textContent = field ? "Preparing preview…" : "Saving…";
    controls.forEach(control => { control.disabled = true; });
    try {
      for (const file of uploads) {
        if (!staged.has(file)) {
          const query = new URLSearchParams({filename: file.name, content_type: file.type});
          const result = await send("/uploads.json?" + query, file, "application/octet-stream");
          staged.set(file, (await result.json()).upload.token);
        }
      }
      if (uploads.length) attrs.uploads = uploads.map(file => ({token: staged.get(file)}));
      if (field) {
        const response = await send("/issues/preview?issue_id=" + form.dataset.issue, JSON.stringify(payload));
        const preview = form.querySelector("#preview_" + field);
        clearPreviews();
        preview.innerHTML = await response.text();
        preview.hidden = false;
        preview.scrollIntoView({block: "nearest"});
        message.textContent = "Preview ready. Changes are unsaved.";
      } else {
        await send(issue + "/edit", JSON.stringify(payload));
        window.location.assign(issue);
      }
    } catch (error) {
      message.classList.add("error");
      message.textContent = error.message;
    } finally {
      controls.forEach(control => { control.disabled = false; });
      busy = false;
    }
  }

  updateSizes();
  form.addEventListener("input", () => {
    message.textContent = "";
    clearPreviews();
    updateSizes();
  });
  form.addEventListener("submit", event => {
    event.preventDefault();
    submit(null);
  });
  buttons.forEach(button => {
    button.addEventListener("click", () => submit(button.dataset.preview));
    button.disabled = false;
  });
  form.querySelector("button[type=submit]").disabled = false;
})();
