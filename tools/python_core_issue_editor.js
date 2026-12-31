// SPDX-License-Identifier: GPL-2.0-or-later
(() => {
  "use strict";
  let form, controls, initial, files, message;
  const staged = new WeakMap();
  const context = document.getElementById("issue-form").dataset;
  const creating = !context.issue;
  const fromRelease = creating && !!JSON.parse(context.selection).fixed_version_id;
  const lock = node => node.elements["issue[lock_version]"]?.value;
  const selectors = ["project_id", "tracker_id", "status_id"];
  let busy = false;

  function value(control) {
    if (control.type === "checkbox") return control.checked;
    if (control.type === "select-multiple") return Array.from(control.selectedOptions, option => option.value);
    return control.value;
  }

  const changed = control => JSON.stringify(initial.get(control)) !== JSON.stringify(value(control));
  const elements = node => Array.from(node.elements).filter(control => control.tagName !== "FIELDSET");

  async function send(path, body, type = "application/json", token) {
    const headers = {"Content-Type": type};
    if (token) headers["X-CSRF-Token"] = token;
    const response = await fetch(path, {
      mode: "same-origin", credentials: "same-origin", redirect: "error",
      ...(body === undefined ? {} : {method: "POST", headers, body})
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
    const attrs = JSON.parse(form.dataset.selection);
    if (lock(form) !== undefined) attrs.lock_version = lock(form);
    for (const control of controls) {
      if (!changed(control)) continue;
      const key = /^issue\[([a-z_]+)\]$/.exec(control.name);
      if (key) attrs[key[1]] = value(control);
      if (control.dataset.clearFile && control.checked) {
        attrs.custom_field_values ??= {};
        attrs.custom_field_values[control.dataset.clearFile] = "";
      }
      if (control.dataset.customId && control.type !== "file") {
        attrs.custom_field_values ??= {};
        attrs.custom_field_values[control.dataset.customId] = value(control);
      }
    }
    const payload = {issue: attrs};
    if (creating) {
      if (form.dataset.copyFrom) payload.copy_from = form.dataset.copyFrom;
      for (const checkbox of form.querySelectorAll("[data-copy-option]:checked")) {
        payload[checkbox.name] = checkbox.value;
      }
      const watchers = form.querySelectorAll('input[name="issue[watcher_user_ids][]"]');
      if (watchers.length) attrs.watcher_user_ids = Array.from(watchers).filter(c => c.checked).map(c => c.value);
      return payload;
    }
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

  async function stage(file) {
    if (!staged.has(file)) {
      const query = new URLSearchParams({filename: file.name, content_type: file.type});
      const token = form.dataset.uploadToken;
      const target = token ? form.action + "/uploads" : "/uploads.json";
      const result = await send(target + "?" + query, file, "application/octet-stream", token);
      staged.set(file, (await result.json()).upload.token);
    }
    return staged.get(file);
  }

  async function submit(field, another = false) {
    if (busy) return;
    message.classList.remove("error");
    const payload = field ? {text: form.elements["issue[" + field + "]"].value} : changes();
    const attrs = field ? payload : payload.issue;
    const removed = form.querySelectorAll('input[name="issue[deleted_attachment_ids][]"]:checked');
    if (removed.length) attrs.deleted_attachment_ids = Array.from(removed, node => node.value);
    const uploads = Array.from(files?.files || []);
    const fieldFiles = field ? [] : controls.filter(node => node.dataset.customId && node.files?.length);
    if (!creating && !field && !uploads.length && !fieldFiles.length && Object.keys(attrs).length === 1 && !payload.time_entry) {
      message.textContent = "No changes to save.";
      return;
    }
    busy = true;
    let created = false;
    message.textContent = field ? "Preparing preview…" : "Saving…";
    controls.forEach(control => { control.disabled = true; });
    try {
      for (const node of fieldFiles) {
        attrs.custom_field_values ??= {};
        attrs.custom_field_values[node.dataset.customId] = {token: await stage(node.files[0])};
      }
      for (const file of uploads) await stage(file);
      if (uploads.length) attrs.uploads = uploads.map(file => ({token: staged.get(file)}));
      if (field) {
        const target = creating ? "project_id=" + JSON.parse(form.dataset.selection).project_id : "issue_id=" + form.dataset.issue;
        const response = await send("/issues/preview?" + target, JSON.stringify(payload), "application/json", form.dataset.previewToken);
        const preview = form.querySelector("#preview_" + field);
        clearPreviews();
        preview.innerHTML = await response.text();
        preview.hidden = false;
        preview.scrollIntoView({block: "nearest"});
        message.textContent = "Preview ready. Changes are unsaved.";
      } else {
        const response = await send(form.action, JSON.stringify(payload), "application/json", form.dataset.saveToken);
        if (creating) {
          created = true;
          // Finish the creation response before navigation cancels outstanding fetches.
          await response.text();
          const target = new URL(response.headers.get("Location"), location.href);
          if (target.origin !== location.origin || !/^\/issues\/[1-9][0-9]*$/.test(target.pathname)) {
            throw new Error("Issue created. Check the project before submitting again.");
          }
          window.location.assign(another ? form.action + "/new" : target.pathname);
        } else {
          window.location.assign("/issues/" + form.dataset.issue);
        }
      }
    } catch (error) {
      message.classList.add("error");
      message.textContent = error.message;
    } finally {
      if (!created) {
        controls.forEach(control => { control.disabled = false; });
        busy = false;
      }
    }
  }

  function restoreDraft(next, nextControls) {
    const key = node => node.type === "checkbox" ? node.name + ":" + node.value : node.name;
    const fields = new Map(nextControls.map(node => [key(node), node]));
    const conflict = new Error("An edited field is unavailable there. Your original draft is still here.");
    for (const old of controls) {
      if (!old.name || selectors.some(name => old.id === "issue_" + name) || !changed(old)) continue;
      const node = fields.get(key(old));
      if (!node || node.type !== old.type) throw conflict;
      if (node.type === "file") node.files = old.files;
      else if (node.type === "checkbox") node.checked = old.checked;
      else if (node.type === "select-multiple") {
        const selected = new Set(value(old));
        for (const option of node.options) option.selected = selected.has(option.value);
        if (node.selectedOptions.length !== selected.size) throw conflict;
      } else {
        node.value = old.value;
        if (node.value !== old.value) throw conflict;
      }
    }
    if (files?.files.length) {
      const replacement = next.querySelector("#files");
      if (!replacement) throw conflict;
      replacement.replaceWith(files);
    }
  }

  async function refresh(control, watcherPage) {
    if (busy) return;
    busy = true;
    const query = new URLSearchParams();
    if (lock(form) !== undefined) query.set("lock_version", lock(form));
    if (form.dataset.copyFrom) query.set("copy_from", form.dataset.copyFrom);
    if (control) {
      const selection = JSON.parse(form.dataset.selection);
      for (const name of selectors) {
        if (control.id === "issue_" + name) {
          query.set(name, control.value);
          break;
        }
        if (selection[name]) query.set(name, selection[name]);
      }
    }
    if (creating) {
      const added = controls.filter(c => c.name === "issue[watcher_user_ids][]" && c.checked && changed(c));
      if (added.length) query.set("watcher_ids", added.map(c => c.value).join(","));
      if (watcherPage) {
        const search = form.querySelector("#watcher-search");
        query.set("watcher_q", search.value);
        query.set("watcher_page", changed(search) ? "1" : watcherPage);
      }
    }
    message.classList.remove("error");
    message.textContent = "Updating fields…";
    controls.forEach(node => { node.disabled = true; });
    try {
      const response = await send((creating ? "/issues/new" : form.action) + "?" + query);
      const page = new DOMParser().parseFromString(await response.text(), "text/html");
      const next = page.getElementById("issue-form");
      if (!next || next.dataset.issue !== form.dataset.issue ||
          next.dataset.copyFrom !== form.dataset.copyFrom || lock(next) !== lock(form)) {
        throw new Error("Unable to refresh fields. Your draft is still here.");
      }
      const nextControls = elements(next);
      const baseline = new Map(nextControls.map(node => [node, value(node)]));
      restoreDraft(next, nextControls);
      document.querySelector("header").replaceWith(page.querySelector("header"));
      form.replaceWith(next);
      bind(next, baseline);
      message.textContent = "Fields updated. Changes are unsaved.";
    } catch (error) {
      if (control && !watcherPage) control.value = initial.get(control);
      message.classList.add("error");
      message.textContent = error.message;
    } finally {
      controls.forEach(node => { node.disabled = false; });
      busy = false;
      if (control) document.getElementById(control.id)?.focus({preventScroll: true});
    }
  }

  function bind(node, baseline) {
    form = node;
    controls = elements(form);
    initial = baseline || new Map(controls.map(control => [control, value(control)]));
    // A parent supplied by the subtask link is an explicit choice, not a server default.
    const parent = form.elements["issue[parent_issue_id]"];
    if (!baseline && creating && !form.dataset.copyFrom && parent?.value) initial.set(parent, "");
    // A release link is an explicit selection. Preserve it or a deliberate clear across draft refreshes.
    const version = form.elements["issue[fixed_version_id]"];
    if (fromRelease && version) initial.set(version, undefined);
    message = form.querySelector("#message");
    files = form.querySelector("#files");
    updateSizes();
    form.addEventListener("change", event => {
      const node = event.target;
      if (node.dataset.clearFile && node.checked) {
        form.querySelector('input[type=file][data-custom-id="' + node.dataset.clearFile + '"]').value = "";
      } else if (node.dataset.customId && node.files?.length) {
        const remove = form.elements["clear_file_" + node.dataset.customId];
        if (remove) remove.checked = false;
      }
    });
    form.addEventListener("input", () => {
      message.textContent = "";
      clearPreviews();
      updateSizes();
    });
    form.addEventListener("submit", event => {
      event.preventDefault();
      submit(null, event.submitter?.hasAttribute("data-continue"));
    });
    for (const name of selectors) {
      const control = form.elements["issue[" + name + "]"];
      control?.addEventListener("change", () => refresh(control));
    }
    const search = form.querySelector("#watcher-search");
    if (search) {
      search.addEventListener("keydown", event => {
        if (event.key === "Enter" && !event.isComposing) {
          event.preventDefault();
          refresh(search, "1");
        }
      });
      form.querySelectorAll("[data-watcher-page]").forEach(button => {
        button.addEventListener("click", () => refresh(search, button.dataset.watcherPage));
      });
    }
    form.querySelector("[data-reset]")?.addEventListener("click", () => refresh(null));
    form.querySelectorAll("[data-preview]").forEach(button => {
      button.addEventListener("click", () => submit(button.dataset.preview));
      button.disabled = false;
    });
    form.querySelectorAll("button[type=submit]").forEach(button => { button.disabled = false; });
  }

  bind(document.getElementById("issue-form"));
})();
