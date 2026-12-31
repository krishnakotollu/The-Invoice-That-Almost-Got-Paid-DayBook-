/* DayBook — Split-screen invoice verification workbench (Vanilla JS) */
(() => {
  "use strict";

  const FIELD_CONFIG = [
    { key: "vendor_name", label: "Vendor Name", full: true, type: "text" },
    { key: "invoice_number", label: "Invoice Number", type: "text", mono: true },
    { key: "po_number", label: "Purchase Order (PO)", type: "text", mono: true },
    { key: "invoice_date", label: "Invoice Date", type: "text", mono: true, placeholder: "YYYY-MM-DD" },
    { key: "due_date", label: "Due Date", type: "text", mono: true, placeholder: "YYYY-MM-DD" },
    { key: "currency", label: "Currency", type: "text", mono: true, placeholder: "GBP" },
    { key: "subtotal", label: "Subtotal (Net)", type: "text", mono: true },
    { key: "tax_rate", label: "VAT / Tax Rate", type: "text", mono: true, placeholder: "20%" },
    { key: "tax_amount", label: "VAT / Tax Amount", type: "text", mono: true },
    { key: "discount", label: "Discount", type: "text", mono: true, placeholder: "0.00" },
    { key: "total_amount", label: "Total Payable", type: "text", mono: true },
    { key: "vendor_tax_id", label: "Vendor VAT / Tax ID", type: "text", mono: true },
    { key: "bank_sort_code", label: "Bank Sort Code", type: "text", mono: true },
    { key: "bank_account_number", label: "Bank Account No", type: "text", mono: true },
    { key: "payment_terms", label: "Payment Terms", type: "text" },
  ];

  const state = {
    activeView: "workbench",
    samples: [],
    currentDoc: null,      // InvoiceExtractionResponse
    originalSnapshot: {},  // fieldKey -> initial extracted string
    editedFields: new Set(),
    pageIndex: 1,
    zoom: 1.0,
    rotation: 0,
    viewMode: "image",     // image | text
    showHighlights: false,
    ledgerFilter: "ALL",
    ledgerSearch: "",
    revalidateTimer: null,
    docsLoaded: { questions: false, verification: false },
  };

  // --- Helpers ---
  const $ = (sel) => document.querySelector(sel);
  const $$ = (sel) => Array.from(document.querySelectorAll(sel));

  function esc(str) {
    return String(str ?? "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;")
      .replace(/'/g, "&#39;");
  }

  function toast(msg, type = "info") {
    const c = $("#toast-container");
    const el = document.createElement("div");
    el.className = `toast ${type}`;
    el.textContent = msg;
    c.appendChild(el);
    setTimeout(() => el.remove(), 4200);
  }

  function statusPill(status) {
    const s = String(status || "").toUpperCase();
    if (s === "SAFE_TO_APPROVE" || s === "PAID" || s === "APPROVED") {
      return `<span class="pill pill-safe">${s.replace(/_/g, " ")}</span>`;
    }
    if (s === "NEEDS_HUMAN_LOOK" || s === "FLAGGED" || s === "HELD") {
      return `<span class="pill pill-warn">${s.replace(/_/g, " ")}</span>`;
    }
    if (s === "HOLD_BLOCKED" || s === "REJECTED_DUPLICATE") {
      return `<span class="pill pill-hold">${s.replace(/_/g, " ")}</span>`;
    }
    return `<span class="pill pill-neutral">${esc(s)}</span>`;
  }

  function fmtMoney(val, cur = "GBP") {
    if (val === null || val === undefined || val === "") return "—";
    const num = Number(String(val).replace(/[^0-9.\-]/g, ""));
    if (Number.isNaN(num)) return esc(val);
    const sym = cur === "USD" ? "$" : cur === "EUR" ? "€" : "£";
    const sign = num < 0 ? "-" : "";
    return `${sign}${sym}${Math.abs(num).toLocaleString("en-GB", { minimumFractionDigits: 2, maximumFractionDigits: 2 })}`;
  }

  // Minimal safe markdown renderer for in-app docs
  function renderMarkdown(md) {
    const lines = md.replace(/\r\n/g, "\n").split("\n");
    let html = "";
    let inList = false;
    let inCode = false;
    let inTable = false;
    let tableHeaderDone = false;

    const inline = (t) =>
      esc(t)
        .replace(/`([^`]+)`/g, "<code>$1</code>")
        .replace(/\*\*([^*]+)\*\*/g, "<strong>$1</strong>")
        .replace(/\*([^*]+)\*/g, "<em>$1</em>");

    const closeLists = () => {
      if (inList) { html += "</ul>"; inList = false; }
      if (inTable) { html += "</tbody></table></div>"; inTable = false; tableHeaderDone = false; }
    };

    for (let i = 0; i < lines.length; i++) {
      const line = lines[i];
      if (line.startsWith("```")) {
        closeLists();
        if (!inCode) { html += "<pre><code>"; inCode = true; }
        else { html += "</code></pre>"; inCode = false; }
        continue;
      }
      if (inCode) { html += esc(line) + "\n"; continue; }

      if (line.trim().startsWith("|") && line.trim().endsWith("|")) {
        if (inList) { html += "</ul>"; inList = false; }
        const cells = line.trim().slice(1, -1).split("|").map((c) => c.trim());
        if (cells.every((c) => /^[-:\s]+$/.test(c))) continue;
        if (!inTable) {
          html += '<div class="table-wrap"><table><thead><tr>' + cells.map((c) => `<th>${inline(c)}</th>`).join("") + "</tr></thead><tbody>";
          inTable = true;
          tableHeaderDone = true;
        } else {
          html += "<tr>" + cells.map((c) => `<td>${inline(c)}</td>`).join("") + "</tr>";
        }
        continue;
      } else if (inTable) {
        html += "</tbody></table></div>"; inTable = false; tableHeaderDone = false;
      }

      if (!line.trim()) { closeLists(); continue; }
      if (line.startsWith("# ")) { closeLists(); html += `<h1>${inline(line.slice(2))}</h1>`; continue; }
      if (line.startsWith("## ")) { closeLists(); html += `<h2>${inline(line.slice(3))}</h2>`; continue; }
      if (line.startsWith("### ")) { closeLists(); html += `<h3>${inline(line.slice(4))}</h3>`; continue; }
      if (line.startsWith("> ")) { closeLists(); html += `<blockquote>${inline(line.slice(2))}</blockquote>`; continue; }
      if (/^[-*]\s+/.test(line.trim())) {
        if (!inList) { html += "<ul>"; inList = true; }
        html += `<li>${inline(line.trim().replace(/^[-*]\s+/, ""))}</li>`;
        continue;
      }
      if (/^\d+\.\s+/.test(line.trim())) {
        if (!inList) { html += "<ul>"; inList = true; }
        html += `<li>${inline(line.trim().replace(/^\d+\.\s+/, ""))}</li>`;
        continue;
      }
      if (line.trim() === "---") { closeLists(); html += "<hr />"; continue; }
      closeLists();
      html += `<p>${inline(line)}</p>`;
    }
    closeLists();
    return html;
  }

  // --- Navigation ---
  function switchView(view) {
    state.activeView = view;
    $$(".nav-tab").forEach((b) => b.classList.toggle("active", b.dataset.view === view));
    $$(".view-panel").forEach((p) => p.classList.toggle("active", p.id === `view-${view}`));

    if (view === "ledger") {
      loadLedger();
      loadSuppliers();
      loadAudit();
    } else if (view === "questions" && !state.docsLoaded.questions) {
      loadDoc("questions", "#doc-questions-content");
    } else if (view === "verification" && !state.docsLoaded.verification) {
      loadDoc("verification", "#doc-verification-content");
    }
  }

  async function loadDoc(name, targetSel) {
    try {
      const r = await fetch(`/api/docs/${name}`);
      if (!r.ok) throw new Error("Failed to load document");
      const data = await r.json();
      $(targetSel).innerHTML = renderMarkdown(data.markdown);
      state.docsLoaded[name] = true;
    } catch {
      $(targetSel).innerHTML = `<p>Could not load ${esc(name)} documentation.</p>`;
    }
  }

  // --- Health & Samples ---
  async function loadHealth() {
    try {
      const r = await fetch("/api/health");
      const data = await r.json();
      $("#engine-label").textContent = data.llm_configured ? "Gemini Vision + Local" : "Local PDF / OCR";
    } catch {
      $("#engine-label").textContent = "Offline";
    }
  }

  async function loadSamples() {
    try {
      const r = await fetch("/api/samples");
      const data = await r.json();
      state.samples = data.samples || [];
      renderSamples();
    } catch {
      $("#sample-grid").innerHTML = `<p style="color:var(--ink-muted);">Sample invoices unavailable.</p>`;
    }
  }

  function renderSamples() {
    const grid = $("#sample-grid");
    grid.innerHTML = state.samples.map((s) => {
      const pill = s.expected === "SAFE_TO_APPROVE"
        ? `<span class="pill pill-safe">Safe</span>`
        : s.expected === "HOLD_BLOCKED"
        ? `<span class="pill pill-hold">Hold</span>`
        : `<span class="pill pill-warn">Review</span>`;
      return `
        <button type="button" class="sample-card" data-sample="${esc(s.file)}">
          <div class="sample-card-top">
            ${pill}
            <span class="sample-format">${esc(s.format)}</span>
          </div>
          <div class="sample-title">${esc(s.title)}</div>
          <div class="sample-vendor">${esc(s.vendor)}</div>
          <div class="sample-desc">${esc(s.scenario)}</div>
        </button>
      `;
    }).join("");

    $$(".sample-card").forEach((btn) => {
      btn.addEventListener("click", () => runSampleExtraction(btn.dataset.sample));
    });
  }

  // --- Upload & Extraction ---
  function showWorkbenchStage(stage) {
    $("#intake-screen").classList.toggle("hidden", stage !== "intake");
    $("#loading-screen").classList.toggle("hidden", stage !== "loading");
    $("#reviewer-screen").classList.toggle("hidden", stage !== "reviewer");
  }

  async function uploadInvoiceFile(file) {
    if (!file) return;
    switchView("workbench");
    $("#loading-title").textContent = `Reading ${file.name}…`;
    showWorkbenchStage("loading");

    const fd = new FormData();
    fd.append("file", file);
    try {
      const r = await fetch("/api/extract", { method: "POST", body: fd });
      const data = await r.json();
      if (!r.ok) throw new Error(data.detail || "Extraction failed");
      loadDocumentIntoReviewer(data);
    } catch (err) {
      toast(err.message || "Could not process invoice", "error");
      showWorkbenchStage("intake");
    }
  }

  async function runSampleExtraction(sampleFile) {
    switchView("workbench");
    $("#loading-title").textContent = `Extracting ${sampleFile}…`;
    showWorkbenchStage("loading");
    try {
      const r = await fetch(`/api/samples/${encodeURIComponent(sampleFile)}/extract`, { method: "POST" });
      const data = await r.json();
      if (!r.ok) throw new Error(data.detail || "Sample extraction failed");
      loadDocumentIntoReviewer(data);
    } catch (err) {
      toast(err.message || "Could not load sample invoice", "error");
      showWorkbenchStage("intake");
    }
  }

  function loadDocumentIntoReviewer(data) {
    state.currentDoc = data;
    state.originalSnapshot = {};
    state.editedFields = new Set();
    state.pageIndex = 1;
    state.zoom = 1.0;
    state.rotation = 0;
    state.viewMode = "image";
    state.showHighlights = data.meta.low_conf_words && data.meta.low_conf_words.length > 0;

    FIELD_CONFIG.forEach((fc) => {
      const f = data.invoice[fc.key];
      state.originalSnapshot[fc.key] = f && f.value != null ? String(f.value) : "";
    });

    $("#reviewer-note").value = "";
    renderReviewerHeader();
    renderViewer();
    renderTriage();
    renderFields();
    renderLineItems();
    renderDecisionCounts();
    showWorkbenchStage("reviewer");
  }

  function renderReviewerHeader() {
    const { meta } = state.currentDoc;
    $("#rev-filename").textContent = meta.file_name;
    $("#rev-engine").textContent = meta.engine === "gemini_vision" ? "Gemini Vision" : "Local PDF + Tesseract";
    $("#rev-conf").textContent = `${Math.round(meta.avg_ocr_confidence * 100)}% avg conf`;
    $("#rev-time").textContent = `${meta.processing_ms} ms`;
  }

  // --- Left Document Viewer ---
  function renderViewer() {
    const { meta } = state.currentDoc;
    const totalPages = meta.pages.length || 1;
    const pageMeta = meta.pages[state.pageIndex - 1] || meta.pages[0];

    $("#mode-image-btn").classList.toggle("active", state.viewMode === "image");
    $("#mode-text-btn").classList.toggle("active", state.viewMode === "text");
    $("#image-controls").classList.toggle("hidden", state.viewMode !== "image");
    $("#page-canvas-wrap").classList.toggle("hidden", state.viewMode !== "image");
    $("#raw-text-pane").classList.toggle("hidden", state.viewMode !== "text");

    if (state.viewMode === "text") {
      $("#raw-text-pane").textContent = pageMeta ? pageMeta.text : meta.raw_text || "(No text extracted)";
    } else if (pageMeta) {
      const img = $("#doc-page-img");
      img.src = pageMeta.image_url;
      img.onload = () => renderOcrOverlay(pageMeta);
      const wrap = $("#page-canvas-wrap");
      wrap.style.transform = `scale(${state.zoom}) rotate(${state.rotation}deg)`;
      $("#zoom-label").textContent = `${Math.round(state.zoom * 100)}%`;
      $("#btn-toggle-boxes").classList.toggle("btn-primary", state.showHighlights);
    }

    $("#viewer-page-info").textContent = `Page ${state.pageIndex} of ${totalPages}` +
      (pageMeta ? ` · ${pageMeta.source_method === "pdf_text" ? "Digital text layer" : `OCR (${Math.round(pageMeta.avg_confidence * 100)}%)`}` : "");
    $("#btn-prev-page").disabled = state.pageIndex <= 1;
    $("#btn-next-page").disabled = state.pageIndex >= totalPages;
  }

  function renderOcrOverlay(pageMeta) {
    const overlay = $("#ocr-overlay");
    if (!state.showHighlights || !pageMeta) {
      overlay.classList.add("hidden");
      overlay.innerHTML = "";
      return;
    }
    const words = (state.currentDoc.meta.low_conf_words || []).filter((w) => w.page === pageMeta.page);
    if (!words.length) {
      overlay.classList.add("hidden");
      overlay.innerHTML = "";
      return;
    }
    overlay.classList.remove("hidden");
    overlay.innerHTML = words.map((w) => {
      const leftPct = (w.left / pageMeta.width) * 100;
      const topPct = (w.top / pageMeta.height) * 100;
      const wPct = (w.width / pageMeta.width) * 100;
      const hPct = (w.height / pageMeta.height) * 100;
      return `<div class="ocr-box" style="left:${leftPct}%;top:${topPct}%;width:${wPct}%;height:${hPct}%;" title="Low OCR confidence: '${esc(w.text)}' (${Math.round(w.conf * 100)}%)"></div>`;
    }).join("");
  }

  // --- Right Triage & Checks ---
  function renderTriage() {
    const { triage, meta, invoice } = state.currentDoc;
    const banner = $("#triage-banner");
    banner.className = "triage-banner";
    let modeClass = "safe";
    if (triage.status === "HOLD_BLOCKED") modeClass = "hold";
    else if (triage.status === "NEEDS_HUMAN_LOOK") modeClass = "warn";
    banner.classList.add(modeClass);

    $("#triage-eyebrow").textContent =
      modeClass === "safe" ? "CLEAR TO APPROVE" : modeClass === "hold" ? "BLOCKED — DO NOT PAY" : "MANUAL REVIEW REQUIRED";
    $("#triage-headline").textContent = triage.headline;
    $("#triage-summary").textContent = triage.summary;
    $("#triage-score").textContent = `${triage.score}`;

    const reasonsList = $("#triage-reasons");
    const bullets = [...triage.blocking_reasons, ...triage.review_reasons];
    if (bullets.length) {
      reasonsList.classList.remove("hidden");
      reasonsList.innerHTML = bullets.map((b) => `<li>${esc(b)}</li>`).join("");
    } else {
      reasonsList.classList.add("hidden");
      reasonsList.innerHTML = "";
    }

    // Pipeline warnings
    const warnStrip = $("#pipeline-warnings");
    if (meta.warnings && meta.warnings.length) {
      warnStrip.classList.remove("hidden");
      warnStrip.innerHTML = meta.warnings.map((w) => `<div><strong>Scan note:</strong> ${esc(w)}</div>`).join("");
    } else {
      warnStrip.classList.add("hidden");
      warnStrip.innerHTML = "";
    }

    // Duplicate side-by-side comparison card
    const dupCard = $("#duplicate-card");
    if (triage.duplicate_matches && triage.duplicate_matches.length) {
      dupCard.classList.remove("hidden");
      const m = triage.duplicate_matches[0];
      $("#dup-match-badge").textContent = `${m.match_type.replace(/_/g, " ")} (${Math.round(m.similarity * 100)}%)`;
      $("#duplicate-body").innerHTML = `
        <p style="margin:0 0 10px; font-size:13px; color:var(--hold);"><strong>${esc(m.reason)}</strong></p>
        <div class="dup-compare">
          <div class="dup-col">
            <h4>Uploaded Invoice</h4>
            <div class="dup-kv"><span>Vendor</span><strong>${esc(invoice.vendor_name.value || "—")}</strong></div>
            <div class="dup-kv"><span>Invoice #</span><span class="mono">${esc(invoice.invoice_number.value || "—")}</span></div>
            <div class="dup-kv"><span>Date</span><span class="mono">${esc(invoice.invoice_date.value || "—")}</span></div>
            <div class="dup-kv"><span>Total</span><strong class="mono">${fmtMoney(invoice.total_amount.value, invoice.currency.value)}</strong></div>
          </div>
          <div class="dup-col" style="border-color:var(--hold-border); background:#fff8f8;">
            <h4>Already in Ledger (#${m.ledger_id})</h4>
            <div class="dup-kv"><span>Vendor</span><strong>${esc(m.vendor_name)}</strong></div>
            <div class="dup-kv"><span>Invoice #</span><span class="mono">${esc(m.invoice_number)}</span></div>
            <div class="dup-kv"><span>Status</span>${statusPill(m.status)}</div>
            <div class="dup-kv"><span>Total</span><strong class="mono">${fmtMoney(m.total_amount, m.currency)}</strong></div>
          </div>
        </div>
      `;
    } else {
      dupCard.classList.add("hidden");
    }

    // Verification checklist
    const passCount = triage.checks.filter((c) => c.severity === "pass").length;
    $("#checks-summary").textContent = `${passCount} of ${triage.checks.length} checks passed`;
    $("#checks-list").innerHTML = triage.checks.map((c) => {
      const icon = c.severity === "pass" ? "✓" : c.severity === "fail" ? "!" : "?";
      return `
        <div class="check-item ${c.severity}">
          <span class="check-dot" aria-hidden="true">${icon}</span>
          <div>
            <div class="check-title">${esc(c.label)}</div>
            <div class="check-msg">${esc(c.message)}</div>
          </div>
        </div>
      `;
    }).join("");
  }

  // --- Editable Fields ---
  function renderFields() {
    const inv = state.currentDoc.invoice;
    const grid = $("#fields-grid");

    grid.innerHTML = FIELD_CONFIG.map((fc) => {
      const f = inv[fc.key] || { value: "", confidence: 0, source: "not_found" };
      const val = f.value ?? "";
      const isEdited = state.editedFields.has(fc.key);

      let badgeHtml = `<span class="conf-badge conf-miss">missing</span>`;
      let lowFlag = false;
      if (isEdited || f.source === "manual") {
        badgeHtml = `<span class="conf-badge conf-manual">edited</span>`;
      } else if (val !== "") {
        const pct = Math.round((f.confidence || 0) * 100);
        if (pct >= 84) badgeHtml = `<span class="conf-badge conf-high">${pct}%</span>`;
        else if (pct >= 70) { badgeHtml = `<span class="conf-badge conf-med">${pct}%</span>`; lowFlag = true; }
        else { badgeHtml = `<span class="conf-badge conf-low">${pct}%</span>`; lowFlag = true; }
      }

      const cls = ["field-input", fc.mono ? "mono" : "", isEdited ? "edited" : "", lowFlag ? "flag-low" : ""].filter(Boolean).join(" ");
      return `
        <div class="field-group ${fc.full ? "full" : ""}">
          <div class="field-label-row">
            <label class="field-label" for="fld-${fc.key}">${esc(fc.label)}</label>
            ${badgeHtml}
          </div>
          <input
            id="fld-${fc.key}"
            data-field="${fc.key}"
            type="${fc.type || "text"}"
            class="${cls}"
            value="${esc(val)}"
            placeholder="${esc(fc.placeholder || "Not found on document")}"
          />
          ${f.evidence ? `<div class="field-evidence" title="${esc(f.evidence)}">src: ${esc(f.evidence)}</div>` : ""}
        </div>
      `;
    }).join("");

    $$("[data-field]").forEach((input) => {
      input.addEventListener("input", (e) => {
        const key = e.target.dataset.field;
        const newVal = e.target.value;
        const fld = state.currentDoc.invoice[key] || { confidence: 1, source: "manual" };
        fld.value = newVal === "" ? null : newVal;
        fld.source = "manual";
        fld.confidence = 1.0;
        state.currentDoc.invoice[key] = fld;

        if (newVal !== (state.originalSnapshot[key] || "")) {
          state.editedFields.add(key);
          e.target.classList.add("edited");
        } else {
          state.editedFields.delete(key);
          e.target.classList.remove("edited");
        }
        renderDecisionCounts();
        scheduleRevalidate();
      });
    });
  }

  // --- Line Items ---
  function renderLineItems() {
    const inv = state.currentDoc.invoice;
    const cur = (inv.currency && inv.currency.value) || "GBP";
    const items = inv.line_items || [];
    const body = $("#line-items-body");

    if (!items.length) {
      body.innerHTML = `<tr><td colspan="6" style="text-align:center; color:var(--ink-muted); padding:16px;">No line items extracted. Click “+ Add line” to enter manually if needed.</td></tr>`;
    } else {
      body.innerHTML = items.map((li, idx) => {
        const hasErr = li.math_ok === false;
        const checkHtml = hasErr
          ? `<span class="pill pill-hold" title="${esc(li.math_note || "Math mismatch")}">≠</span>`
          : li.math_ok === true
          ? `<span class="pill pill-safe" title="qty × unit price matches line total">✓</span>`
          : `<span style="color:var(--ink-muted);">—</span>`;
        return `
          <tr class="${hasErr ? "row-error" : ""}">
            <td><input class="cell-input" data-li-idx="${idx}" data-li-k="description" value="${esc(li.description)}" title="${esc(li.description)}" /></td>
            <td class="num"><input class="cell-input num" data-li-idx="${idx}" data-li-k="quantity" value="${li.quantity ?? ""}" /></td>
            <td class="num"><input class="cell-input num" data-li-idx="${idx}" data-li-k="unit_price" value="${li.unit_price ?? ""}" /></td>
            <td class="num"><input class="cell-input num" data-li-idx="${idx}" data-li-k="line_total" value="${li.line_total ?? ""}" /></td>
            <td style="text-align:center;">${checkHtml}</td>
            <td><button class="btn btn-sm btn-ghost" data-li-del="${idx}" title="Remove row">&times;</button></td>
          </tr>
          ${hasErr ? `<tr class="row-error"><td colspan="6" style="padding:2px 10px 8px; font-size:11.5px; color:var(--hold);"><strong>Arithmetic discrepancy:</strong> ${esc(li.math_note)}</td></tr>` : ""}
        `;
      }).join("");
    }

    const lineSum = items.reduce((acc, it) => acc + (Number(it.line_total) || 0), 0);
    const subVal = inv.subtotal && inv.subtotal.value ? Number(inv.subtotal.value) : null;
    const taxVal = inv.tax_amount && inv.tax_amount.value ? Number(inv.tax_amount.value) : 0;
    const totVal = inv.total_amount && inv.total_amount.value ? Number(inv.total_amount.value) : null;
    const gap = subVal !== null ? Math.abs(lineSum - subVal) : null;

    $("#math-bar").innerHTML = `
      <div>Line sum: <strong class="mono">${fmtMoney(lineSum, cur)}</strong> ${subVal !== null ? `vs Subtotal <strong class="mono">${fmtMoney(subVal, cur)}</strong>` : ""}</div>
      <div>${gap !== null ? (gap <= 0.05 ? `<span class="pill pill-safe">Lines match subtotal</span>` : `<span class="pill pill-hold">Gap ${fmtMoney(gap, cur)}</span>`) : ""}
        &nbsp; Total: <strong class="mono">${fmtMoney(totVal, cur)}</strong> (VAT ${fmtMoney(taxVal, cur)})
      </div>
    `;

    $$("[data-li-idx]").forEach((inp) => {
      inp.addEventListener("change", (e) => {
        const idx = Number(e.target.dataset.liIdx);
        const k = e.target.dataset.liK;
        const v = e.target.value.trim();
        if (k === "description") items[idx][k] = v;
        else items[idx][k] = v === "" ? null : Number(v.replace(/[^0-9.\-]/g, ""));
        scheduleRevalidate(120);
      });
    });
    $$("[data-li-del]").forEach((btn) => {
      btn.addEventListener("click", () => {
        items.splice(Number(btn.dataset.liDel), 1);
        renderLineItems();
        scheduleRevalidate(80);
      });
    });
  }

  function renderDecisionCounts() {
    const n = state.editedFields.size;
    $("#changes-count-label").textContent = n === 0 ? "0 manual corrections" : `${n} manual correction${n === 1 ? "" : "s"} (logged in audit)`;
  }

  function scheduleRevalidate(delay = 360) {
    clearTimeout(state.revalidateTimer);
    $("#edit-status-hint").textContent = "Re-checking rules…";
    state.revalidateTimer = setTimeout(async () => {
      if (!state.currentDoc) return;
      try {
        const r = await fetch("/api/revalidate", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            document_id: state.currentDoc.document_id,
            file_hash: state.currentDoc.meta.file_hash,
            invoice: state.currentDoc.invoice,
            meta_avg_confidence: state.currentDoc.meta.avg_ocr_confidence,
            meta_warnings: state.currentDoc.meta.warnings || [],
          }),
        });
        if (!r.ok) return;
        const data = await r.json();
        state.currentDoc.invoice = data.invoice;
        state.currentDoc.triage = data.triage;
        renderTriage();
        renderLineItems();
        $("#edit-status-hint").textContent = "Rules updated live";
      } catch {
        $("#edit-status-hint").textContent = "Could not re-check right now";
      }
    }, delay);
  }

  // --- Decisions & Export ---
  async function submitDecision(decision) {
    if (!state.currentDoc) return;
    const changes = Array.from(state.editedFields).map((key) => ({
      field: key,
      from: state.originalSnapshot[key] || "",
      to: (state.currentDoc.invoice[key] && state.currentDoc.invoice[key].value) || "",
    }));

    if (decision === "APPROVED" && state.currentDoc.triage.status === "HOLD_BLOCKED") {
      const ok = window.confirm(
        "This invoice has BLOCKING hold issues (e.g. duplicate, math error, bank change, or credit note). Are you sure you want to override and approve it?"
      );
      if (!ok) return;
    }

    try {
      const r = await fetch("/api/decisions", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          document_id: state.currentDoc.document_id,
          file_name: state.currentDoc.meta.file_name,
          file_hash: state.currentDoc.meta.file_hash,
          decision,
          reviewer_name: $("#reviewer-name").value.trim() || "AP Clerk",
          reviewer_note: $("#reviewer-note").value.trim(),
          invoice: state.currentDoc.invoice,
          triage_status: state.currentDoc.triage.status,
          triage_score: state.currentDoc.triage.score,
          field_changes: changes,
        }),
      });
      if (!r.ok) throw new Error("Failed to save decision");
      toast(`Recorded as ${decision.replace(/_/g, " ")} in payment ledger.`, "success");
      loadLedger();
      loadAudit();
    } catch (err) {
      toast(err.message || "Could not save decision", "error");
    }
  }

  function exportJson() {
    if (!state.currentDoc) return;
    const blob = new Blob([JSON.stringify(state.currentDoc, null, 2)], { type: "application/json" });
    const a = document.createElement("a");
    a.href = URL.createObjectURL(blob);
    a.download = `${(state.currentDoc.invoice.invoice_number.value || "invoice").replace(/[^a-zA-Z0-9\-_]/g, "_")}.json`;
    a.click();
    toast("Exported structured JSON.");
  }

  function exportCsv() {
    if (!state.currentDoc) return;
    const inv = state.currentDoc.invoice;
    const val = (k) => (inv[k] && inv[k].value != null ? String(inv[k].value) : "");
    const headers = ["vendor_name", "invoice_number", "po_number", "invoice_date", "due_date", "currency", "subtotal", "tax_amount", "total_amount", "bank_sort_code", "bank_account_number", "triage_status"];
    const row = [...headers.slice(0, -1).map(val), state.currentDoc.triage.status];
    const csv = headers.join(",") + "\n" + row.map((x) => `"${String(x).replace(/"/g, '""')}"`).join(",") + "\n";
    const blob = new Blob([csv], { type: "text/csv" });
    const a = document.createElement("a");
    a.href = URL.createObjectURL(blob);
    a.download = `${(val("invoice_number") || "invoice").replace(/[^a-zA-Z0-9\-_]/g, "_")}.csv`;
    a.click();
    toast("Exported ERP-ready CSV row.");
  }

  // --- Ledger, Suppliers, Audit ---
  async function loadLedger() {
    const params = new URLSearchParams();
    if (state.ledgerFilter && state.ledgerFilter !== "ALL") params.set("status", state.ledgerFilter);
    if (state.ledgerSearch) params.set("q", state.ledgerSearch);
    try {
      const r = await fetch(`/api/ledger?${params.toString()}`);
      const data = await r.json();
      const body = $("#ledger-tbody");
      if (!data.invoices.length) {
        body.innerHTML = `<tr><td colspan="8" style="text-align:center; padding:24px; color:var(--ink-muted);">No matching ledger records.</td></tr>`;
        return;
      }
      body.innerHTML = data.invoices.map((row) => `
        <tr>
          <td class="mono"><strong>${esc(row.invoice_number)}</strong></td>
          <td>${esc(row.vendor_name)}</td>
          <td class="mono">${esc(row.po_number || "—")}</td>
          <td class="mono">${esc(row.invoice_date || "—")}</td>
          <td class="num mono"><strong>${fmtMoney(row.total_amount, row.currency)}</strong></td>
          <td>${statusPill(row.status)}</td>
          <td>
            <div style="font-weight:500;">${esc(row.reviewer_name || "—")}</div>
            ${row.reviewer_note ? `<div style="font-size:11.5px; color:var(--ink-muted);">${esc(row.reviewer_note)}</div>` : ""}
            ${row.field_changes && row.field_changes.length ? `<div style="font-size:11px; color:var(--accent);">${row.field_changes.length} manual edit(s)</div>` : ""}
          </td>
          <td class="mono" style="font-size:11.5px; color:var(--ink-muted);">${esc((row.recorded_at || "").slice(0, 10))}</td>
        </tr>
      `).join("");
    } catch {
      toast("Could not load payment ledger", "error");
    }
  }

  async function loadSuppliers() {
    try {
      const r = await fetch("/api/suppliers");
      const data = await r.json();
      $("#suppliers-tbody").innerHTML = data.suppliers.map((s) => `
        <tr>
          <td><strong>${esc(s.name)}</strong>${s.aliases ? `<div style="font-size:11.5px; color:var(--ink-muted);">Aliases: ${esc(s.aliases)}</div>` : ""}</td>
          <td class="mono">${esc(s.vat_number || "—")}</td>
          <td class="mono">${esc(s.sort_code || "—")}</td>
          <td class="mono">${esc(s.account_number || "—")}</td>
          <td class="mono">${esc(s.default_po_prefix || "—")}</td>
          <td>Net ${s.payment_terms_days || 30}d</td>
        </tr>
      `).join("");
    } catch {
      toast("Could not load suppliers", "error");
    }
  }

  async function loadAudit() {
    try {
      const r = await fetch("/api/audit");
      const data = await r.json();
      const body = $("#audit-tbody");
      if (!data.events.length) {
        body.innerHTML = `<tr><td colspan="4" style="text-align:center; padding:24px; color:var(--ink-muted);">No audit events yet. Upload or review an invoice to start logging.</td></tr>`;
        return;
      }
      body.innerHTML = data.events.map((e) => `
        <tr>
          <td class="mono" style="font-size:11.5px; white-space:nowrap;">${esc((e.created_at || "").replace("T", " ").replace("Z", ""))}</td>
          <td><span class="pill pill-neutral">${esc(e.event_type)}</span></td>
          <td>${esc(e.actor)}</td>
          <td>${esc(e.summary)}</td>
        </tr>
      `).join("");
    } catch {
      toast("Could not load audit trail", "error");
    }
  }

  // --- Wire Events ---
  function bindEvents() {
    $$(".nav-tab").forEach((b) => b.addEventListener("click", () => switchView(b.dataset.view)));
    $("#brand-home").addEventListener("click", (e) => { e.preventDefault(); switchView("workbench"); });

    // Upload triggers
    const fileInput = $("#global-file-input");
    $("#btn-upload-top").addEventListener("click", () => fileInput.click());
    $("#btn-choose-file").addEventListener("click", (e) => { e.stopPropagation(); fileInput.click(); });
    $("#dropzone").addEventListener("click", () => fileInput.click());
    fileInput.addEventListener("change", () => {
      if (fileInput.files && fileInput.files[0]) uploadInvoiceFile(fileInput.files[0]);
      fileInput.value = "";
    });

    const dz = $("#dropzone");
    ["dragenter", "dragover"].forEach((ev) => dz.addEventListener(ev, (e) => { e.preventDefault(); dz.classList.add("dragover"); }));
    ["dragleave", "drop"].forEach((ev) => dz.addEventListener(ev, (e) => { e.preventDefault(); dz.classList.remove("dragover"); }));
    dz.addEventListener("drop", (e) => {
      const f = e.dataTransfer && e.dataTransfer.files && e.dataTransfer.files[0];
      if (f) uploadInvoiceFile(f);
    });

    // Reviewer controls
    $("#btn-back-intake").addEventListener("click", () => showWorkbenchStage("intake"));
    $("#btn-export-json").addEventListener("click", exportJson);
    $("#btn-export-csv").addEventListener("click", exportCsv);

    $("#mode-image-btn").addEventListener("click", () => { state.viewMode = "image"; renderViewer(); });
    $("#mode-text-btn").addEventListener("click", () => { state.viewMode = "text"; renderViewer(); });
    $("#btn-toggle-boxes").addEventListener("click", () => {
      state.showHighlights = !state.showHighlights;
      const pageMeta = state.currentDoc.meta.pages[state.pageIndex - 1];
      renderOcrOverlay(pageMeta);
      $("#btn-toggle-boxes").classList.toggle("btn-primary", state.showHighlights);
    });
    $("#btn-zoom-in").addEventListener("click", () => { state.zoom = Math.min(2.2, state.zoom + 0.2); renderViewer(); });
    $("#btn-zoom-out").addEventListener("click", () => { state.zoom = Math.max(0.6, state.zoom - 0.2); renderViewer(); });
    $("#btn-rotate-view").addEventListener("click", () => { state.rotation = (state.rotation + 90) % 360; renderViewer(); });
    $("#btn-prev-page").addEventListener("click", () => { if (state.pageIndex > 1) { state.pageIndex--; renderViewer(); } });
    $("#btn-next-page").addEventListener("click", () => {
      if (state.pageIndex < state.currentDoc.meta.pages.length) { state.pageIndex++; renderViewer(); }
    });

    $("#btn-add-line").addEventListener("click", () => {
      if (!state.currentDoc) return;
      const items = state.currentDoc.invoice.line_items;
      items.push({ id: items.length + 1, description: "", quantity: 1, unit_price: 0, line_total: 0, confidence: 1 });
      renderLineItems();
    });

    $("#btn-approve").addEventListener("click", () => submitDecision("APPROVED"));
    $("#btn-hold-flag").addEventListener("click", () => submitDecision("FLAGGED"));
    $("#btn-reject-dup").addEventListener("click", () => submitDecision("REJECTED_DUPLICATE"));

    // Ledger subtabs & filters
    $$(".subtab").forEach((st) => {
      st.addEventListener("click", () => {
        $$(".subtab").forEach((x) => x.classList.toggle("active", x === st));
        ["ledger-invoices", "ledger-suppliers", "ledger-audit"].forEach((id) => {
          $(`#subtab-${id}`).classList.toggle("hidden", id !== st.dataset.subtab);
        });
      });
    });

    $$("#ledger-filters .filter-pill").forEach((pill) => {
      pill.addEventListener("click", () => {
        $$("#ledger-filters .filter-pill").forEach((p) => p.classList.toggle("active", p === pill));
        state.ledgerFilter = pill.dataset.status;
        loadLedger();
      });
    });

    let searchTimer = null;
    $("#ledger-search").addEventListener("input", (e) => {
      clearTimeout(searchTimer);
      searchTimer = setTimeout(() => { state.ledgerSearch = e.target.value.trim(); loadLedger(); }, 250);
    });

    $("#btn-reset-demo").addEventListener("click", async () => {
      if (!window.confirm("Reset the ledger and approved suppliers back to the initial council demo seed?")) return;
      await fetch("/api/reset-demo", { method: "POST" });
      toast("Demo ledger reset.");
      loadLedger();
      loadSuppliers();
      loadAudit();
    });

    // Supplier modal
    const modal = $("#supplier-modal");
    const closeModal = () => modal.classList.add("hidden");
    $("#btn-open-supplier-modal").addEventListener("click", () => modal.classList.remove("hidden"));
    $("#btn-close-supplier-modal").addEventListener("click", closeModal);
    $("#btn-cancel-supplier").addEventListener("click", closeModal);
    $("#btn-save-supplier").addEventListener("click", async () => {
      const name = $("#sup-name").value.trim();
      if (!name) { toast("Supplier name is required", "error"); return; }
      try {
        const r = await fetch("/api/suppliers", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            name,
            vat_number: $("#sup-vat").value.trim(),
            default_po_prefix: $("#sup-po").value.trim(),
            sort_code: $("#sup-sort").value.trim(),
            account_number: $("#sup-acct").value.trim(),
          }),
        });
        if (!r.ok) throw new Error("Failed to add supplier");
        toast(`Added '${name}' to approved suppliers.`, "success");
        ["#sup-name", "#sup-vat", "#sup-po", "#sup-sort", "#sup-acct"].forEach((id) => { $(id).value = ""; });
        closeModal();
        loadSuppliers();
        loadAudit();
      } catch (err) {
        toast(err.message, "error");
      }
    });
  }

  // Init
  bindEvents();
  loadHealth();
  loadSamples();
})();
