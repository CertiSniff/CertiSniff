"use strict";

// Preserve additions saved in the previous hosted watchlist.
const watchlistStorage = "certisniff.watchlist.v1:/intel/:";
const draftBrands = new Map();

function watchlistBrands() {
  const rows = new Map(catalog.brands.map((row) => [brandKey(row.brand), row]));
  try {
    for (const key of Object.keys(localStorage)) {
      if (!key.startsWith(watchlistStorage)) continue;
      const row = JSON.parse(localStorage.getItem(key));
      if (["brand", "bucket", "official_domains", "aliases"].every((field) => typeof row?.[field] === "string"))
        if (!rows.has(brandKey(row.brand))) rows.set(brandKey(row.brand), row);
    }
  } catch {
    // The bundled watchlist and in-memory drafts also work without browser storage.
  }
  for (const [key, row] of draftBrands) if (!rows.has(key)) rows.set(key, row);
  return [...rows.values()].sort((a, b) => a.brand.localeCompare(b.brand));
}

const industryLabel = (industry) => industry.replaceAll("_", " ").replace(/^./, (c) => c.toUpperCase());
const splitTerms = (value) => [...new Set(value.toLowerCase().split(/[;,]/).map((term) => term.trim()).filter(Boolean))];

function readBrandForm(form) {
  const fields = form.elements;
  const brand = fields.brand.value.trim();
  if (!brand || watchlistBrands().some((row) => brandKey(row.brand) === brandKey(brand)))
    throw new Error(brand ? "This brand is already on the watchlist." : "Enter a brand name.");
  const bucket = fields.industry.value.trim().toLowerCase().replace(/[ _-]+/g, "_");
  if (!/^[a-z0-9]+(?:_[a-z0-9]+)*$/.test(bucket)) throw new Error("Use letters and numbers for the industry.");
  const domains = splitTerms(fields.domains.value).map((input) => {
    const host = parseDomain(input);
    if (!host || /[/@:#?%\\]/.test(input) || host.length > 253 || !/[a-z]/.test(host.split(".").at(-1)) ||
        !host.split(".").every((label) => /^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$/.test(label)))
      throw new Error("Enter bare, valid domains such as example.com.");
    return host;
  });
  const aliases = splitTerms(fields.aliases.value);
  if (!domains.length || !aliases.length || !aliases.every((alias) => /^[a-z0-9][a-z0-9-]{1,61}[a-z0-9]$/.test(alias)))
    throw new Error("Provide at least one domain and aliases of 3–63 letters, digits, or hyphens.");
  return {brand, bucket, official_domains: [...new Set(domains)].join(";"), aliases: aliases.join(";"),
    context_required: fields.context.checked ? "TRUE" : "FALSE"};
}

function downloadWatchlist() {
  const fields = ["brand", "bucket", "official_domains", "aliases", "context_required"];
  const quote = (value) => '"' + String(value ?? "").replace(/^[=+@\-\t\r]/, "'$&").replaceAll('"', '""') + '"';
  const csv = [fields, ...watchlistBrands().map((row) => fields.map((field) => row[field]))]
    .map((row) => row.map(quote).join(",")).join("\r\n");
  const url = URL.createObjectURL(new Blob([csv], {type: "text/csv;charset=utf-8"}));
  const link = element("a");
  link.href = url;
  link.download = "certisniff-watchlist.csv";
  link.click();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}

function startWatchlist(route) {
  const dialog = byId("brand-dialog");
  const form = byId("brand-editor");
  const search = byId("brand-search");
  const industry = byId("brand-industry");
  const limit = 12;
  let watchPage = 0;
  search.value = route.get("brand") ?? "";

  function fillIndustries() {
    const value = industry.value || route.get("industry") || "";
    const names = [...new Set(watchlistBrands().map((row) => row.bucket))].sort();
    industry.replaceChildren(new Option("All industries", ""), ...names.map((name) => new Option(industryLabel(name), name)));
    industry.value = names.includes(value) ? value : "";
    byId("brand-industries").replaceChildren(...names.map((name) => new Option(industryLabel(name))));
  }

  function inspectBrand(row, note = "") {
    form.hidden = true;
    setText("brand-dialog-title", row.brand);
    setText("brand-dialog-subtitle", note || industryLabel(row.bucket));
    const facts = element("dl", undefined, "brand-facts");
    for (const [label, value] of [["Official domains", row.official_domains.split(";").join(", ")],
      ["Matching aliases", row.aliases.split(";").join(", ")],
      ["Context word", row.context_required === "TRUE" ? "Required" : "Optional"]]) {
      facts.append(element("dt", label), element("dd", value));
    }
    const searchLink = element("a", "Search detections for " + row.brand, "detail-link");
    searchLink.href = "/?" + new URLSearchParams({view: "search", brand: row.brand});
    byId("brand-detail").replaceChildren(facts, searchLink);
    if (!dialog.open) dialog.showModal();
  }

  function renderBrands() {
    const query = search.value.trim().toLowerCase();
    const all = watchlistBrands();
    const filtered = all.filter((row) => (!industry.value || row.bucket === industry.value) &&
      [row.brand, row.official_domains, row.aliases].some((value) => value.toLowerCase().includes(query)));
    watchPage = Math.min(watchPage, Math.max(0, Math.ceil(filtered.length / limit) - 1));
    const start = watchPage * limit;
    const rows = filtered.slice(start, start + limit).map((row) => {
      const tr = element("tr");
      const name = element("td");
      const button = actionButton(row.brand, () => inspectBrand(row));
      button.className = "campaign-button";
      name.append(button);
      tr.append(name, element("td", industryLabel(row.bucket)), element("td", row.official_domains.split(";")[0]),
        element("td", row.aliases.split(";").length));
      return tr;
    });
    byId("brand-rows").replaceChildren(...rows);
    setText("brand-count", number(filtered.length) + " of " + number(all.length) + " monitored brands");
    setText("brand-page", filtered.length ? number(start + 1) + "–" + number(start + rows.length) +
      " of " + number(filtered.length) : "0 brands");
    byId("brand-empty").hidden = Boolean(rows.length);
    byId("brand-prev").disabled = !watchPage;
    byId("brand-next").disabled = start + rows.length >= filtered.length;
  }

  byId("close-brand").addEventListener("click", () => dialog.close());
  byId("add-brand").addEventListener("click", () => {
    form.reset();
    form.hidden = false;
    byId("brand-detail").replaceChildren();
    setText("brand-dialog-title", "Add brand");
    setText("brand-dialog-subtitle", "Draft changes are saved in this browser.");
    setText("brand-error", "");
    dialog.showModal();
    form.elements.brand.focus();
  });
  form.addEventListener("submit", (event) => {
    event.preventDefault();
    try {
      const row = readBrandForm(form);
      let note = "Brand saved in this browser.";
      try {
        localStorage.setItem(watchlistStorage + brandKey(row.brand), JSON.stringify(row));
      } catch {
        draftBrands.set(brandKey(row.brand), row);
        note = "Brand saved for this session. Export the watchlist before closing.";
      }
      fillIndustries();
      search.value = row.brand;
      industry.value = "";
      watchPage = 0;
      renderBrands();
      inspectBrand(row, note);
    } catch (error) {
      setText("brand-error", error.message);
    }
  });
  for (const input of [search, industry]) input.addEventListener(input === search ? "input" : "change", () => {
    watchPage = 0;
    renderBrands();
  });
  byId("brand-prev").addEventListener("click", () => { watchPage -= 1; renderBrands(); });
  byId("brand-next").addEventListener("click", () => { watchPage += 1; renderBrands(); });
  byId("export-brands").addEventListener("click", downloadWatchlist);
  window.addEventListener("storage", (event) => {
    if (!event.key || event.key.startsWith(watchlistStorage)) {
      fillIndustries();
      renderBrands();
    }
  });
  fillIndustries();
  renderBrands();
}

const metricNumber = (value) => Number.isFinite(value) ? number(value) : "—";
const metricTime = (value) => value ? shortTime(value) + " UTC" : "—";

function renderUploads(ingest) {
  const values = ingest.intervals ?? [];
  const peak = Math.max(1, ...values.map((point) => point.entries));
  byId("upload-bars").replaceChildren(...values.map(({from, entries}) => {
    const item = element("div", undefined, "upload-bin");
    const fill = element("div", undefined, "upload-bin-fill");
    fill.style.setProperty("--height", Math.max(entries ? 4 : 0, entries / peak * 100) + "%");
    item.title = shortTime(from) + " UTC · " + number(entries) + " CT entries";
    item.tabIndex = 0;
    item.setAttribute("aria-label", item.title);
    item.append(element("strong", number(entries)), fill, element("small", shortTime(from)));
    return item;
  }));
}

function renderPipeline({ingest, detector}) {
  const batch = detector.last_batch;
  const exact = Number.isFinite(batch.parsed_rows);
  for (const [id, value] of Object.entries({
    "ingest-total": ingest.entries_15m, "ingest-tiles": ingest.tiles_15m,
    "clean-tiles": batch.tiles, "clean-parsed": batch.parsed_rows, "clean-site-rows": batch.cleaned_sites,
    "write-new": batch.inserted_rows, "write-updated": batch.updated_rows, "write-tiles": detector.processed_tiles,
  })) setText(id, metricNumber(value));
  setText("ingest-bytes", Number.isFinite(ingest.compressed_bytes_15m) ?
    new Intl.NumberFormat("en-US", {maximumFractionDigits: 1}).format(ingest.compressed_bytes_15m / 1e6) + " MB" : "—");
  setText("ingest-last", metricTime(ingest.last_uploaded_at));
  setText("ingest-status", ingest.status === "available" ? "Measured" : ingest.status === "unavailable" ? "Unavailable" : "Waiting");
  setText("clean-status", exact ? "Batch reported" : detector.status === "available" ? "Tile counts" : "Waiting");
  setText("write-status", exact ? "Batch reported" : "Row counts pending");
  setText("pipeline-refresh", ingest.sampled_at ? "Storage checked " + metricTime(ingest.sampled_at) : "Waiting for upload metrics");
  setText("ingest-note", ingest.status === "available" ? "Cloud Storage · full Certificate Transparency tiles" :
    ingest.status === "unavailable" ? "Storage check failed. Showing the last available sample." : "Cloud Storage metrics are unavailable.");
  setText("batch-duration", Number.isFinite(batch.seconds) ? "Last batch · " + duration(batch.seconds) : "Waiting for a batch");
  const rows = detector.batches.slice(0, 8).map((entry) => {
    const row = element("tr");
    for (const text of [metricTime(entry.finished_at), metricNumber(entry.tiles), metricNumber(entry.parsed_rows),
      metricNumber(entry.cleaned_sites), metricNumber(entry.inserted_rows), duration(entry.seconds)]) row.append(element("td", text));
    return row;
  });
  byId("batch-rows").replaceChildren(...rows);
  byId("batch-empty").hidden = Boolean(rows.length);
  setText("batch-empty", !exact && detector.status === "available" && Number.isFinite(detector.input_entry_capacity) ?
    "The current worker reported " + number(batch.tiles) + " tiles (" + number(detector.input_entry_capacity) +
    " input entries at full capacity). Parsed, cleaned, and written row counts appear when the worker publishes batch metrics." :
    "No completed batch measurements are available.");
  renderUploads(ingest);
}

function renderIngestionPreview({ingest}) {
  setText("overview-ingest-total", metricNumber(ingest.entries_15m));
  setText("overview-ingest-caption", ingest.status === "available" ?
    "Raw uploads · Last 30 minutes" : ingest.sampled_at ?
      "Last available sample · " + metricTime(ingest.sampled_at) : "Upload metrics are unavailable.");
  const values = ingest.intervals ?? [];
  const peak = Math.max(1, ...values.map((point) => point.entries));
  byId("overview-ingest-bars").replaceChildren(...values.map(({from, entries}) => {
    const bin = element("div", undefined, "ingest-bin");
    const bar = element("i");
    bar.style.setProperty("--level", (100 * entries / peak) + "%");
    bin.append(bar);
    bin.title = shortTime(from) + " UTC · " + number(entries) + " entries";
    bin.tabIndex = 0;
    bin.setAttribute("aria-label", bin.title);
    return bin;
  }));
}

async function refreshPipeline(view) {
  try {
    const response = await fetch("/api/pipeline", {cache: "no-store"});
    if (!response.ok) throw new Error("Pipeline metrics unavailable");
    const payload = await response.json();
    if (view === "overview") renderIngestionPreview(payload);
    else renderPipeline(payload);
  } catch {
    setText(view === "overview" ? "overview-ingest-caption" : "pipeline-refresh", "Metrics unavailable · retrying");
  } finally {
    setTimeout(() => refreshPipeline(view), 15000);
  }
}

function startWorkspacePages(view, route) {
  if (view === "watchlist") startWatchlist(route);
  if (view === "pipeline" || view === "overview") refreshPipeline(view);
}
