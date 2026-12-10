"use strict";

const $ = (selector) => document.querySelector(selector);
const { daily, runs, brands, buckets, findings } = snapshot;
const format = (number) => number.toLocaleString("en-US");
const compact = (number) => (number / 1e6).toFixed(1) + "M";
const sum = (key) => runs.reduce((total, row) => total + row[key], 0);
const escapeHTML = (value) =>
  String(value ?? "").replace(
    /[&<>"']/g,
    (char) =>
      ({
        "&": "&amp;",
        "<": "&lt;",
        ">": "&gt;",
        '"': "&quot;",
        "'": "&#39;",
      })[char],
  );
const readable = (text) =>
  text.replaceAll("_", " ").replace(/^./, (c) => c.toUpperCase());
const paths = {
  overview: "M3 3h7v7H3z M14 3h7v7h-7z M3 14h7v7H3z M14 14h7v7h-7z",
  watchlist: "M3 6h18v14H3z M8 6V3h8v3 M3 12h18",
  runs: "M3 12h4l3-8 4 16 3-8h4",
  findings: "M12 3l8 3v6q0 6-8 10-8-4-8-10V6z M12 8v5 M12 16v.1",
  certificate: "M5 3h11l3 3v15H5z M9 8h6 M9 12h6 M9 16h3",
  stack: "M2 7l10-5 10 5-10 5z M2 12l10 5 10-5 M2 17l10 5 10-5",
  download: "M12 3v12 M7 10l5 5 5-5 M4 16v4h16v-4",
  search: "M16 16l5 5 M18 10a8 8 0 1 1-16 0 8 8 0 0 1 16 0",
  calendar: "M3 5h18v16H3z M7 3v4 M17 3v4 M3 10h18",
};
const icon = (key) =>
  '<svg class="icon" aria-hidden="true" viewBox="0 0 24 24"><path d="' +
  paths[key] +
  '"/></svg>';
const pages = {
  overview: [
    "Overview",
    "Monitoring overview",
    "November 14–30, 2026 · Certificate Transparency",
  ],
  watchlist: [
    "Watchlist",
    "Brand watchlist",
    "Explore monitored brands, matching aliases, and official domains.",
  ],
  findings: [
    "Findings",
    "Detection findings",
    "Inspect candidate brand lookalikes and the evidence behind each match.",
  ],
  runs: [
    "Run history",
    "Parsing runs",
    "Processing volumes and completion times for each recorded Spark run.",
  ],
};
let current, exportRows, catalogPage, filtered, selectedBucket, query;
const pageSize = 20;
$("nav").innerHTML = Object.entries(pages)
  .map(
    ([key, [label]]) => '<a href="#' + key + '">' + icon(key) + label + "</a>",
  )
  .join("");
$("#export").innerHTML = icon("download") + "Export CSV";

function metric(label, value, caption, symbol) {
  return `<article class="metric"><div class="metric-head"><span class="symbol">${icon(symbol)}</span><small>${label}</small></div><strong>${value}</strong><p>${caption}</p></article>`;
}
function table(headers, rows) {
  return (
    '<div class="scroll"><table><thead><tr>' +
    headers.map((h) => '<th scope="col">' + h + "</th>").join("") +
    "</tr></thead><tbody>" +
    rows.join("") +
    "</tbody></table></div>"
  );
}
function runTable() {
  return table(
    [
      "Run",
      "Window (UTC)",
      "Log entries",
      "Certificates",
      "Duplicates",
      "Duration",
      "Status",
    ],
    [...runs]
      .reverse()
      .map(
        (r) =>
          `<tr><td class="runid">RUN-${String(r.number).padStart(2, "0")}</td><td>${r.window}</td><td class="num">${format(r.entries)}</td><td class="num">${format(r.certs)}</td><td>${r.duplicates}</td><td>${r.duration}</td><td><span class="status">Complete</span></td></tr>`,
      ),
  );
}
function coverage() {
  const sorted = Object.entries(buckets).sort((a, b) => b[1] - a[1]);
  return sorted
    .map(
      ([key, count]) =>
        `<a href="#watchlist/${encodeURIComponent(key)}" class="bucket"><span>${escapeHTML(readable(key))}</span><span class="track"><i style="width:${(100 * count) / sorted[0][1]}%"></i></span><b>${count}</b></a>`,
    )
    .join("");
}
const officialDomains = new Map();
for (const brand of brands) {
  for (const domain of brand.official_domains.split(";")) {
    const key = domain.trim().toLowerCase();
    if (!officialDomains.has(key)) officialDomains.set(key, new Set());
    officialDomains.get(key).add(brand.brand);
  }
}

function lookupDomain(input) {
  let host;
  try {
    const value = input.trim();
    if (!value || /[\\\s]/u.test(value)) throw new Error();
    const url = new URL(
      /^[a-z][a-z0-9+.-]*:\/\//i.test(value) ? value : "https://" + value,
    );
    if (
      !["http:", "https:"].includes(url.protocol) ||
      url.username ||
      url.password
    )
      throw new Error();
    host = url.hostname.toLowerCase().replace(/\.$/, "");
    if (
      host.length > 253 ||
      !host.includes(".") ||
      !host
        .split(".")
        .every((label) => /^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$/.test(label))
    )
      throw new Error();
  } catch {
    return { error: "Enter a domain or an HTTP(S) URL, such as amazon.com." };
  }
  const labels = host.split(".");
  for (let i = 0; i < labels.length - 1; i++) {
    const official = labels.slice(i).join(".");
    if (officialDomains.has(official))
      return { official, brands: officialDomains.get(official) };
  }
  return {
    error: host + " has no official domain match in the brand watchlist.",
  };
}

function renderLookup(event) {
  event?.preventDefault();
  const result = $("#lookup-result");
  const value = $("#domain-input").value;
  const run =
    $("#lookup-source").value === "example"
      ? snapshot.example_lookup
      : findings;
  if (!value.trim()) {
    result.textContent = "";
    return;
  }
  const match = lookupDomain(value);
  if (match.error) {
    result.textContent = match.error;
    return;
  }
  if (!run?.by_brand) {
    result.innerHTML =
      "The count for " +
      escapeHTML(match.official) +
      ' is unavailable until a detection run is loaded. <a class="textlink" href="#findings">View findings</a>';
    return;
  }
  result.innerHTML = [...match.brands]
    .map((brand) => {
      const { count, examples } = Object.hasOwn(run.by_brand, brand)
        ? run.by_brand[brand]
        : { count: 0, examples: [] };
      const list = examples
        .map((host) => "<li><code>" + escapeHTML(host) + "</code></li>")
        .join("");
      return `<div class="lookup-answer"><strong>${format(count)} suspected lookalike hostname${count === 1 ? "" : "s"}</strong>
      <p>${escapeHTML(brand)} · ${escapeHTML(match.official)} · ${escapeHTML(run.source)}</p>
      ${list ? '<ul aria-label="Matching hostnames">' + list + "</ul>" : ""}
      ${count > examples.length ? "<p>Showing " + examples.length + " of " + format(count) + " hostnames.</p>" : ""}</div>`;
    })
    .join("");
}

function overview() {
  $("#view").innerHTML =
    `<section class="lookup" aria-labelledby="lookup-title">
    <div class="lookup-body"><h2 id="lookup-title">Domain lookup</h2>
    <p>Find suspected lookalikes for a brand’s official domain.</p>
    <form id="lookup-form">
      <div class="lookup-search">${icon("search")}<input id="domain-input" aria-label="Brand domain or URL" type="text" required placeholder="Enter a domain or URL" autocapitalize="none" spellcheck="false">
      <button class="button lookup-submit" type="submit">Find lookalikes <span aria-hidden="true">→</span></button></div>
      <label class="dataset">Dataset<select id="lookup-source"><option value="run">Detection run${findings?.by_brand ? "" : " · unavailable"}</option>
        <option value="example">Example · synthetic data</option></select></label>
    </form></div>
    <div id="lookup-result" role="status" aria-live="polite"></div></section>
    <section class="metrics" aria-label="Snapshot totals">
    ${metric("Certificates", compact(sum("certs")), "After per-run deduplication", "certificate")}
    ${metric("Log entries", compact(sum("entries")), "Across all parsing runs", "stack")}
    ${metric("Watched brands", format(brands.length), "Across " + Object.keys(buckets).length + " industry groups", "findings")}
    ${metric("Days observed", daily.length, "Nov 14 – 30, 2026 · UTC", "calendar")}
    </section><div class="dashboard-grid"><section class="panel chart">
    <div class="sectionhead"><div><h2>Certificate activity</h2></div><select id="range" aria-label="Chart date range"><option value="17">All 17 days</option><option value="7">Last 7 days</option></select></div>
    <svg class="plot" role="group" aria-label="Daily certificate counts"></svg><div class="chartmeta"><span>Certificates per day</span><span id="readout"></span></div></section>
    <section class="panel"><div class="sectionhead"><div><h2>Brand coverage</h2><p>Watchlist distribution by industry</p></div></div><div class="coverage">${coverage()}</div><a class="textlink coverage-link" href="#watchlist">Explore watchlist →</a></section></div>
    <section class="panel"><div class="sectionhead"><div><h2>Parsing runs</h2><p>Sycamore 2027h1 · November 2026</p></div><a class="textlink" href="#runs">Run history →</a></div>${runTable()}</section>`;
  $("#lookup-source").value = findings?.by_brand ? "run" : "example";
  $("#lookup-form").onsubmit = renderLookup;
  $("#lookup-source").onchange = renderLookup;
  $("#domain-input").oninput = () => {
    $("#lookup-result").textContent = "";
  };
  $("#range").onchange = drawChart;
  drawChart();
}
function drawChart() {
  const days = daily.slice(-Number($("#range").value));
  const svg = $(".plot");
  const width = Math.max(230, svg.clientWidth),
    height = svg.clientHeight;
  const left = 40,
    right = 10,
    top = 10,
    bottom = height - 23;
  const x = (i) => left + (i * (width - left - right)) / (days.length - 1);
  const y = (v) => bottom - ((v / 1e6 - 16) * (bottom - top)) / 5;
  const points = days.map((d, i) => x(i) + "," + y(d.count)).join(" ");
  const grid = [16, 17, 18, 19, 20, 21]
    .map(
      (n) =>
        `<text x="0" y="${y(n * 1e6) + 3}">${n}M</text><path d="M${left} ${y(n * 1e6)}H${width - right}" stroke="var(--line)" stroke-dasharray="3 4"/>`,
    )
    .join("");
  const step = Math.ceil(
    (days.length - 1) / Math.max(2, Math.floor(width / 95)),
  );
  const labels = days
    .map((d, i) =>
      i === days.length - 1 || (i % step === 0 && days.length - 1 - i >= step)
        ? `<text x="${x(i)}" y="${height - 4}" text-anchor="${i === 0 ? "start" : i === days.length - 1 ? "end" : "middle"}">Nov ${d.day}</text>`
        : "",
    )
    .join("");
  const dots = days
    .map(
      (d, i) =>
        `<g tabindex="0" role="img" aria-label="Nov ${d.day}, ${format(d.count)} certificates"><circle cx="${x(i)}" cy="${y(d.count)}" r="9" fill="transparent"/><circle cx="${x(i)}" cy="${y(d.count)}" r="2.8" fill="#ffffff" stroke="var(--chart-line)"/></g>`,
    )
    .join("");
  svg.innerHTML = `<defs><linearGradient id="fill" x2="0" y2="1" gradientUnits="objectBoundingBox"><stop stop-color="var(--chart-fill)" stop-opacity=".38"/><stop offset="1" stop-color="var(--chart-fill)" stop-opacity=".02"/></linearGradient></defs>${grid}<polygon points="${left},${bottom} ${points} ${width - right},${bottom}" fill="url(#fill)"/><polyline points="${points}" fill="none" stroke="var(--chart-line)" stroke-width="2.8" stroke-linejoin="round"/>${dots}${labels}`;
  const summary =
    "Daily avg. " +
    compact(days.reduce((s, d) => s + d.count, 0) / days.length);
  $("#readout").textContent = summary;
  svg.querySelectorAll("g").forEach((g) => {
    g.onfocus = g.onpointerenter = () =>
      ($("#readout").textContent = g.getAttribute("aria-label"));
    g.onblur = g.onpointerleave = () => ($("#readout").textContent = summary);
  });
  exportRows = days.map((d) => ({
    date: "2026-11-" + d.day,
    certificates: d.count,
  }));
}
function detail(row) {
  const fields =
    current === "watchlist"
      ? [
          ["Industry", readable(row.bucket)],
          ["Official domains", row.official_domains.split(";").join(", ")],
          ["Matching aliases", row.aliases.split(";").join(", ")],
          ["Context required", row.context_required],
        ]
      : Object.entries(row).map(([k, v]) => [readable(k), v]);
  $("#dialogContent").innerHTML =
    '<h2 id="detail-title">' +
    escapeHTML(row.brand) +
    "</h2><dl>" +
    fields
      .map(
        ([k, v]) =>
          "<dt>" + escapeHTML(k) + "</dt><dd>" + escapeHTML(v) + "</dd>",
      )
      .join("") +
    "</dl>";
  $("#detail").showModal();
}
function catalog() {
  const isBrands = current === "watchlist";
  if (!isBrands && !findings) {
    $("#view").innerHTML =
      `<section class="panel findings-state" aria-labelledby="findings-status">
        <div class="findings-message">
          <div class="file-stack" aria-hidden="true"><span>${icon("certificate")}</span></div>
          <h2 id="findings-status">No detection run loaded</h2>
          <p>Load your detector results to review flagged hostnames, or explore the domain lookup with example data.</p>
          <a class="button primary" href="#overview/example">Try example lookup <span aria-hidden="true">→</span></a>
        </div>
        <details class="setup">
          <summary>${icon("stack")} Load a detection run</summary>
          <div><p>From the repository root, rebuild the snapshot using the Parquet output from <code>spark_detect.py</code>, then refresh this page.</p>
          <pre class="help"><code>python3 dashboard/build.py --findings data/results/lookalikes</code></pre></div>
        </details>
      </section>`;
    $("#export").hidden = true;
    return;
  }
  $("#view").innerHTML =
    `<section class="panel"><div class="actions"><input type="search" id="query" aria-label="Search records" placeholder="${isBrands ? "Search brands, domains, aliases…" : "Search hosts or brands…"}"><select id="bucket" aria-label="Industry"><option value="">All industries</option></select><span id="count" class="count" aria-live="polite"></span></div><div id="records"></div><div class="pager"></div></section>`;
  const rows = isBrands ? brands : findings.rows;
  [...new Set(rows.map((r) => r.bucket))]
    .sort()
    .forEach((k) => $("#bucket").add(new Option(readable(k), k)));
  $("#bucket").value = selectedBucket;
  function filter() {
    query = $("#query").value.trim().toLowerCase();
    filtered = rows.filter(
      (r) =>
        (!$("#bucket").value || r.bucket === $("#bucket").value) &&
        Object.values(r).some((v) => String(v).toLowerCase().includes(query)),
    );
    catalogPage = 0;
    renderRecords();
  }
  $("#query").oninput = filter;
  $("#bucket").onchange = filter;
  filter();
}
function renderRecords() {
  const isBrands = current === "watchlist",
    start = catalogPage * pageSize;
  const visible = filtered.slice(start, start + pageSize);
  const headers = isBrands
    ? ["Brand", "Industry", "Official domain", "Context required"]
    : ["Hostname", "Brand", "Industry", "Match method"];
  const rows = visible.map((r, i) => {
    const fields = isBrands
      ? [
          r.brand,
          readable(r.bucket),
          r.official_domains.split(";")[0],
          r.context_required === "TRUE" ? "Yes" : "No",
        ]
      : [r.name, r.brand, readable(r.bucket), readable(r.match_method)];
    return (
      '<tr><td><button class="tablelink" data-row="' +
      i +
      '">' +
      escapeHTML(fields[0]) +
      "</button></td>" +
      fields
        .slice(1)
        .map((v) => "<td>" + escapeHTML(v) + "</td>")
        .join("") +
      "</tr>"
    );
  });
  $("#records").innerHTML = rows.length
    ? table(headers, rows)
    : '<p class="empty">No matching records.</p>';
  $("#count").textContent =
    format(filtered.length) +
    (isBrands ? " brand" : " finding") +
    (filtered.length === 1 ? "" : "s") +
    (!isBrands && findings.rows.length < findings.total
      ? " · snapshot of " +
        format(findings.rows.length) +
        " of " +
        format(findings.total)
      : "");
  document
    .querySelectorAll("[data-row]")
    .forEach((b) => (b.onclick = () => detail(visible[b.dataset.row])));
  const pages = Math.max(1, Math.ceil(filtered.length / pageSize));
  $(".pager").innerHTML =
    `<button class="button" id="prev" ${catalogPage === 0 ? "disabled" : ""}>Previous</button> Page ${catalogPage + 1} of ${pages} <button class="button" id="next" ${catalogPage + 1 >= pages ? "disabled" : ""}>Next</button>`;
  $("#prev").onclick = () => {
    catalogPage--;
    renderRecords();
  };
  $("#next").onclick = () => {
    catalogPage++;
    renderRecords();
  };
  exportRows = filtered;
  $("#export").disabled = !filtered.length;
}
function route() {
  let [key, industry] = location.hash.slice(1).split("/");
  current = Object.hasOwn(pages, key) ? key : "overview";
  selectedBucket = Object.hasOwn(buckets, industry) ? industry : "";
  const [label, title, subtitle] = pages[current];
  $("h1").textContent = title;
  $("#subtitle").textContent = subtitle;
  document.title = label + " · CertiSniff";
  document.querySelectorAll("nav a").forEach((a) => {
    if (a.hash === "#" + current) a.setAttribute("aria-current", "page");
    else a.removeAttribute("aria-current");
  });
  $("#export").hidden = false;
  $("#export").disabled = false;
  if ($("#detail").open) $("#detail").close();
  if (current === "overview") {
    overview();
    if (industry === "example") {
      $("#domain-input").value = "amazon.com";
      $("#lookup-source").value = "example";
      renderLookup();
      $("#domain-input").focus();
    }
  } else if (current === "runs") {
    $("#view").innerHTML =
      '<section class="panel">' +
      runTable() +
      '<p class="table-note">Each run keeps the earliest observation per serial and issuer within its own window. Certificates crossing run boundaries can appear twice.</p></section>';
    exportRows = runs;
  } else catalog();
  window.scrollTo(0, 0);
}
$("#export").onclick = () => {
  const keys = Object.keys(exportRows[0]);
  const quote = (v) =>
    '"' +
    String(v ?? "")
      .replace(/^[=+@\-\t\r]/, (c) => "'" + c)
      .replaceAll('"', '""') +
    '"';
  const csv = [keys, ...exportRows.map((r) => keys.map((k) => r[k]))]
    .map((r) => r.map(quote).join(","))
    .join("\r\n");
  const url = URL.createObjectURL(
    new Blob([csv], { type: "text/csv;charset=utf-8" }),
  );
  const link = document.createElement("a");
  link.href = url;
  link.download = "certisniff-" + current + ".csv";
  link.click();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
};
$("#close").onclick = () => $("#detail").close();
window.addEventListener("hashchange", route);
window.addEventListener("resize", () => {
  if (current === "overview") drawChart();
});
route();
