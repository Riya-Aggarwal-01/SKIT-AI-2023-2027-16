/*
 * SheetGrid: renders Excel/CSV data (from Users/office.py) as a spreadsheet,
 * with sheet tabs, column letters and row numbers. With {editable: true}
 * cells can be edited, and rows/columns added or deleted.
 *
 *   const grid = SheetGrid.create(containerEl, data, {editable: true});
 *   grid.getChanges()  ->  {sheets: [{name, deleted_rows, cells: [[row, col, text]]}]}
 */
(function () {
  function colLetter(n) {
    let s = "";
    while (n > 0) {
      const m = (n - 1) % 26;
      s = String.fromCharCode(65 + m) + s;
      n = Math.floor((n - 1) / 26);
    }
    return s;
  }

  function create(container, data, options) {
    const editable = !!(options && options.editable);
    const onChange = (options && options.onChange) || function () {};
    const sheets = (data && data.sheets) || [];
    const state = sheets.map(() => ({ deleted: [], colCount: 0, selectedRow: null }));
    let active = 0;

    container.innerHTML = "";
    container.classList.add("sheet-grid");

    if (!sheets.length) {
      container.innerHTML = '<p class="grid-empty">This file has no visible sheets.</p>';
      return { getChanges: () => ({ sheets: [] }) };
    }

    const panes = [];
    const tabs = document.createElement("div");
    tabs.className = "sheet-tabs";

    sheets.forEach((sheet, si) => {
      const pane = document.createElement("div");
      pane.className = "sheet-pane";
      pane.style.display = si === 0 ? "" : "none";

      if (sheet.truncated) {
        const note = document.createElement("div");
        note.className = "grid-note";
        note.textContent = "This sheet is large. Only the first part is shown" +
          (editable ? " and adding rows is turned off." : ".");
        pane.appendChild(note);
      }

      const scroller = document.createElement("div");
      scroller.className = "grid-scroll";
      const table = document.createElement("table");
      table.className = "grid-table";

      const colCount = sheet.colWidths.length;
      state[si].colCount = colCount;

      const colgroup = document.createElement("colgroup");
      colgroup.appendChild(Object.assign(document.createElement("col"), { style: "width:46px" }));
      sheet.colWidths.forEach(w => {
        const col = document.createElement("col");
        col.style.minWidth = w + "px";
        col.style.width = w + "px";
        colgroup.appendChild(col);
      });
      table.appendChild(colgroup);

      const thead = document.createElement("thead");
      const hr = document.createElement("tr");
      hr.appendChild(Object.assign(document.createElement("th"), { className: "corner" }));
      for (let c = 1; c <= colCount; c++) {
        hr.appendChild(Object.assign(document.createElement("th"), { textContent: colLetter(c) }));
      }
      thead.appendChild(hr);
      table.appendChild(thead);

      const tbody = document.createElement("tbody");
      sheet.rows.forEach((row, ri) => {
        tbody.appendChild(buildRow(si, ri + 1, row, colCount));
      });
      table.appendChild(tbody);
      scroller.appendChild(table);
      pane.appendChild(scroller);
      container.appendChild(pane);
      panes.push({ pane, table, tbody, thead: hr, colgroup });

      const tab = document.createElement("button");
      tab.type = "button";
      tab.className = "sheet-tab" + (si === 0 ? " active" : "");
      tab.textContent = sheet.name;
      tab.addEventListener("click", () => switchTo(si));
      tabs.appendChild(tab);
    });

    if (sheets.length > 1 || editable) container.appendChild(tabs);

    function switchTo(si) {
      active = si;
      panes.forEach((p, i) => (p.pane.style.display = i === si ? "" : "none"));
      tabs.querySelectorAll(".sheet-tab").forEach((t, i) => t.classList.toggle("active", i === si));
    }

    function buildRow(si, origRow, row, colCount) {
      const tr = document.createElement("tr");
      tr.dataset.orig = origRow || "";
      const rh = document.createElement("th");
      rh.className = "row-head";
      rh.textContent = origRow || "";
      if (editable) {
        rh.title = "Click to select this row";
        rh.addEventListener("click", () => selectRow(si, tr));
      }
      tr.appendChild(rh);

      for (let c = 1; c <= colCount; c++) {
        const cell = row ? row[c - 1] : null;
        if (cell && cell.h) continue; // hidden part of a merged cell
        tr.appendChild(buildCell(c, cell));
      }
      return tr;
    }

    function buildCell(c, cell) {
      const td = document.createElement("td");
      td.dataset.col = c;
      const display = (cell && cell.v) || "";
      const formula = (cell && cell.f) || "";
      if (cell && cell.s) td.setAttribute("style", cell.s);
      if (cell && cell.rs) td.rowSpan = cell.rs;
      if (cell && cell.cs) td.colSpan = cell.cs;

      if (formula && !display) {
        td.textContent = formula;
        td.classList.add("formula-uncached");
        td.title = "Formula: result is calculated when the file is opened in Excel";
      } else {
        td.textContent = display;
        if (formula) td.title = formula;
      }

      if (editable) {
        const raw = formula || display;
        td.dataset.orig = raw;
        td.dataset.value = raw;
        td.dataset.display = td.textContent;
        td.contentEditable = "true";
        td.spellcheck = false;
        td.addEventListener("focus", () => {
          // Show the formula while editing, like Excel's formula bar.
          if (td.dataset.value !== td.textContent) td.textContent = td.dataset.value;
          selectCell(td);
        });
        td.addEventListener("input", () => {
          td.dataset.value = td.innerText.replace(/\n$/, "");
          markChanged(td);
        });
        td.addEventListener("blur", () => {
          if (td.dataset.value === td.dataset.orig) td.textContent = td.dataset.display;
        });
        td.addEventListener("keydown", e => {
          if (e.key === "Enter" && !e.shiftKey) {
            e.preventDefault();
            moveFocus(td, 1, 0);
          } else if (e.key === "Tab") {
            e.preventDefault();
            moveFocus(td, 0, e.shiftKey ? -1 : 1);
          } else if (e.key === "Escape") {
            td.textContent = td.dataset.orig;
            td.dataset.value = td.dataset.orig;
            markChanged(td);
            td.blur();
          }
        });
        td.addEventListener("paste", e => {
          e.preventDefault();
          const text = (e.clipboardData || window.clipboardData).getData("text");
          document.execCommand("insertText", false, text.replace(/\r?\n$/, ""));
        });
      }
      return td;
    }

    function markChanged(td) {
      td.classList.toggle("changed", td.dataset.value !== td.dataset.orig);
      onChange();
    }

    function moveFocus(td, dRow, dCol) {
      const tr = td.parentElement;
      if (dCol) {
        let next = dCol > 0 ? td.nextElementSibling : td.previousElementSibling;
        if (next && next.tagName === "TD") next.focus();
        return;
      }
      const col = td.dataset.col;
      let row = tr.nextElementSibling;
      while (row) {
        const target = row.querySelector('td[data-col="' + col + '"]');
        if (target) { target.focus(); return; }
        row = row.nextElementSibling;
      }
    }

    function selectCell(td) {
      container.querySelectorAll("tr.selected").forEach(r => r.classList.remove("selected"));
      state[active].selectedRow = td.parentElement;
    }

    function selectRow(si, tr) {
      container.querySelectorAll("tr.selected").forEach(r => r.classList.remove("selected"));
      tr.classList.add("selected");
      state[si].selectedRow = tr;
    }

    function renumber(si) {
      // Row headers show the row number the row will have after saving.
      Array.from(panes[si].tbody.rows).forEach((tr, i) => {
        tr.querySelector(".row-head").textContent = i + 1;
      });
    }

    // ----- public actions (edit mode) -----
    function addRow() {
      const si = active;
      if (sheets[si].truncated) {
        alert("Adding rows is turned off for this sheet because it is too large to show in full.");
        return;
      }
      const tr = buildRow(si, null, null, state[si].colCount);
      tr.classList.add("new-row");
      panes[si].tbody.appendChild(tr);
      renumber(si);
      const first = tr.querySelector("td");
      if (first) first.focus();
      onChange();
    }

    function addColumn() {
      const si = active;
      const p = panes[si];
      const c = ++state[si].colCount;
      const col = document.createElement("col");
      col.style.width = "100px";
      col.style.minWidth = "100px";
      p.colgroup.appendChild(col);
      p.thead.appendChild(Object.assign(document.createElement("th"), { textContent: colLetter(c) }));
      Array.from(p.tbody.rows).forEach(tr => tr.appendChild(buildCell(c, null)));
      onChange();
    }

    function deleteRow() {
      const si = active;
      const tr = state[si].selectedRow;
      if (!tr || !tr.parentElement) {
        alert("Click a row number (or a cell in the row) first, then press Delete Row.");
        return;
      }
      if (!confirm("Delete row " + tr.querySelector(".row-head").textContent + "?")) return;
      if (tr.dataset.orig) state[si].deleted.push(parseInt(tr.dataset.orig, 10));
      tr.remove();
      state[si].selectedRow = null;
      renumber(si);
      onChange();
    }

    function getChanges() {
      return {
        sheets: sheets.map((sheet, si) => {
          const cells = [];
          Array.from(panes[si].tbody.rows).forEach((tr, i) => {
            const isNew = !tr.dataset.orig;
            tr.querySelectorAll("td").forEach(td => {
              const value = td.dataset.value || "";
              if (isNew ? value !== "" : value !== td.dataset.orig) {
                cells.push([i + 1, parseInt(td.dataset.col, 10), value]);
              }
            });
          });
          return { name: sheet.name, deleted_rows: state[si].deleted.slice(), cells };
        })
      };
    }

    function hasChanges() {
      const ch = getChanges();
      return ch.sheets.some(s => s.cells.length || s.deleted_rows.length);
    }

    return { addRow, addColumn, deleteRow, getChanges, hasChanges };
  }

  window.SheetGrid = { create };
})();
