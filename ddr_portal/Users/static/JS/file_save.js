/*
 * Shared save helper for the file editors.
 *
 *   FileSaver.init({saveUrl, csrfToken, statusEl});
 *   FileSaver.markDirty();
 *   await FileSaver.save(blob);   // posts the new content as a file upload
 */
(function () {
  let cfg = {};
  let dirty = false;
  let saving = false;

  function setStatus(text, cls) {
    if (!cfg.statusEl) return;
    cfg.statusEl.className = "fv-status " + (cls || "");
    cfg.statusEl.innerHTML = text;
  }

  function toast(text, isError) {
    let el = document.querySelector(".fv-toast");
    if (!el) {
      el = document.createElement("div");
      el.className = "fv-toast";
      document.body.appendChild(el);
    }
    el.textContent = text;
    el.classList.toggle("error", !!isError);
    el.classList.add("show");
    clearTimeout(el._t);
    el._t = setTimeout(() => el.classList.remove("show"), 3000);
  }

  function markDirty() {
    if (!dirty) {
      dirty = true;
      setStatus('<i class="bi bi-circle-fill" style="font-size:8px"></i> Unsaved changes', "unsaved");
    }
  }

  function markClean() {
    dirty = false;
    setStatus('<i class="bi bi-check-circle"></i> All changes saved', "saved");
  }

  async function save(blob) {
    if (saving) return false;
    saving = true;
    setStatus('<i class="bi bi-arrow-repeat"></i> Saving…', "");
    try {
      const form = new FormData();
      form.append("content", blob, "content");
      const res = await fetch(cfg.saveUrl, {
        method: "POST",
        headers: { "X-CSRFToken": cfg.csrfToken },
        body: form,
        credentials: "same-origin"
      });
      let data = {};
      try { data = await res.json(); } catch (e) { /* non-JSON error page */ }
      if (!res.ok || !data.success) throw new Error(data.error || ("Server returned " + res.status));
      markClean();
      toast("File saved successfully");
      return true;
    } catch (err) {
      setStatus('<i class="bi bi-exclamation-triangle"></i> Save failed', "error");
      toast("Save failed: " + err.message, true);
      return false;
    } finally {
      saving = false;
    }
  }

  window.addEventListener("beforeunload", e => {
    if (dirty) { e.preventDefault(); e.returnValue = ""; }
  });

  window.FileSaver = {
    init: c => { cfg = c; setStatus('<i class="bi bi-check-circle"></i> No changes yet', ""); },
    markDirty, markClean, save, toast,
    isDirty: () => dirty
  };
})();
