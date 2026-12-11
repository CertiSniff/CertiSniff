"use strict";

const byId = (id) => document.getElementById(id);
const number = (value) => new Intl.NumberFormat("en-US").format(value ?? 0);
const utc = (value, options) => value ? new Intl.DateTimeFormat("en-US", {
  timeZone: "UTC", ...options,
}).format(new Date(value)) : "—";
const dateLabel = (value) => utc(value, {month: "short", day: "numeric", year: "numeric"});
const timeLabel = (value) => utc(value, {hour: "2-digit", minute: "2-digit", second: "2-digit", hour12: false});
const shortTime = (value) => utc(value, {hour: "2-digit", minute: "2-digit", hour12: false});
const pageSize = 8;
const labels = {likely_coordinated: "Likely coordinated", needs_review: "Needs review",
  weak_evidence: "Weak evidence", pending: "Pending review", candidate: "Candidate"};
const feeds = {connected: "Live feed connected", waiting: "Historical snapshot", stale: "Live feed delayed",
  unavailable: "Live feed unavailable"};
let snapshot;
let signature;
let selected;
let page = 0;

function element(tag, text, className) {
  const node = document.createElement(tag);
  if (text !== undefined) node.textContent = text;
  if (className) node.className = className;
  return node;
}

function setText(id, text) {
  byId(id).textContent = text;
}

function duration(seconds) {
  if (!Number.isFinite(seconds) || seconds < 0) return "—";
  const rounded = Math.round(seconds);
  return rounded < 60 ? rounded + "s" : Math.floor(rounded / 60) + "m " + rounded % 60 + "s";
}

function status(row) {
  return row.investigation?.verdict?.verdict ?? row.review?.verdict ??
    (row.selected_for_review || row.source === "live" ? "pending" : "candidate");
}

function badge(row) {
  const state = status(row);
  return element("span", labels[state] ?? labels.candidate, "badge " + state);
}

function showFeed(mode) {
  const node = byId("feed-status");
  node.className = "feed " + mode;
  node.replaceChildren(element("span"), document.createTextNode(feeds[mode] ?? "Connecting"));
}

function renderSummary() {
  const {metrics, live, campaigns} = snapshot;
  const historical = campaigns.filter((row) => row.source === "historical");
  const reviewed = historical.filter((row) => row.review);
  const calls = reviewed.reduce((count, row) => count + row.review.model_calls, 0);
  showFeed(live.status);
  setText("run-date", dateLabel(metrics.target_date));
  setText("feed-caption", live.data_through ? "Live data through " + dateLabel(live.data_through) + " " +
    shortTime(live.data_through) + " UTC" :
    live.status === "connected" ? "Live worker waiting for new tiles" : "Awaiting a live worker");
  setText("stat-rows", number(metrics.target_domain_rows + metrics.history_domain_rows));
  setText("stat-time", duration(metrics.elapsed_seconds_before_queue_export) + " before queue export");
  setText("stat-sites", number(metrics.target_unique_sites));
  setText("stat-matches", number(metrics.target_suspicious_sites) + " lookalike rule matches");
  setText("stat-campaigns", number(metrics.shortlisted_campaigns));
  setText("stat-brands", "Across " + number(new Set(historical.map((row) => row.brand)).size) + " brands");
  setText("stat-reviewed", number(reviewed.length));
  setText("stat-calls", number(calls) + (calls === 1 ? " actual Groq call" : " actual Groq calls"));

  const stages = [["Target-day rows", metrics.target_domain_rows], ["Unique sites", metrics.target_unique_sites],
    ["Matched sites", metrics.target_suspicious_sites], ["Shortlisted", metrics.shortlisted_campaigns],
    ["Groq calls", calls]];
  byId("pipeline-stages").replaceChildren(...stages.map(([label, value]) => {
    const card = element("article", undefined, "pipeline-item");
    card.append(element("strong", number(value)), element("span", label));
    return card;
  }));
  setText("pipeline-foot", number(metrics.history_domain_rows) + " prior-day rows established the history baseline. " +
    number(metrics.target_domain_rows) + " per-row model calls is a hypothetical comparison.");
}

function filteredCampaigns() {
  const search = byId("search").value.trim().toLowerCase();
  const source = byId("source").value;
  const review = byId("review-status").value;
  return snapshot.campaigns.filter((row) => {
    const category = row.review || row.investigation?.verdict ? "reviewed" : status(row);
    return (source === "all" || source === row.source) &&
      (review === "all" || review === category) &&
      (row.brand + " " + row.pattern).toLowerCase().includes(search);
  });
}

function renderList() {
  if (!snapshot) return;
  const records = filteredCampaigns();
  const total = records.length;
  const pageCount = Math.max(1, Math.ceil(total / pageSize));
  page = Math.min(page, pageCount - 1);
  const shown = records.slice(page * pageSize, (page + 1) * pageSize);
  if (!records.some((row) => row.campaign_id === selected)) selected = shown[0]?.campaign_id;
  const rows = shown.map((row) => {
    const tr = document.createElement("tr");
    const title = document.createElement("td");
    const button = element("button", row.brand, "campaign-button");
    button.type = "button";
    button.setAttribute("aria-label", "Inspect " + row.brand + " campaign, " + number(row.site_count) + " sites");
    button.append(element("small", row.pattern));
    if (row.campaign_id === selected) {
      tr.classList.add("selected");
      button.setAttribute("aria-current", "true");
    }
    button.addEventListener("click", () => {
      selected = row.campaign_id;
      renderList();
      if (matchMedia("(max-width: 675px)").matches) byId("detail").scrollIntoView({block: "start"});
      else byId("campaign-rows").querySelector("[aria-current]").focus({preventScroll: true});
    });
    title.append(button);
    const state = document.createElement("td");
    state.append(badge(row));
    tr.append(title, element("td", number(row.site_count)), element("td", shortTime(row.first_seen)), state);
    return tr;
  });
  byId("campaign-rows").replaceChildren(...rows);
  const liveCount = snapshot.campaigns.filter((row) => row.source === "live").length;
  setText("list-subtitle", number(snapshot.campaigns.length) + " campaigns loaded" +
    (liveCount ? " · " + number(liveCount) + " live" : ""));
  setText("page-label", total ? number(page * pageSize + 1) + "–" +
    number(Math.min((page + 1) * pageSize, total)) + " of " + number(total) : "0 campaigns");
  byId("empty").hidden = Boolean(total);
  setText("empty", byId("source").value === "live" && !liveCount ? "No live campaigns published yet." :
    "No campaigns match these filters.");
  byId("previous").disabled = page === 0;
  byId("next").disabled = page >= pageCount - 1;
  byId("reset-filters").hidden = !byId("search").value && byId("source").value === "all" &&
    byId("review-status").value === "all";
  renderDetail(records.find((row) => row.campaign_id === selected));
}

function section(title, text) {
  const node = element("div", undefined, "detail-section");
  node.append(element("h3", title));
  if (text) node.append(element("p", text));
  return node;
}

function renderDetail(row) {
  const panel = byId("detail");
  if (!row) {
    panel.replaceChildren(element("div", "Select a campaign to inspect its evidence.", "empty"));
    return;
  }
  const header = element("div", undefined, "detail-title");
  const title = element("div");
  title.append(element("small", row.source === "live" ? "Live campaign" : "Historical campaign"), element("h2", row.brand));
  header.append(title, badge(row));
  const time = element("time", dateLabel(row.first_seen) + " · " + timeLabel(row.first_seen) + " UTC");
  if (row.first_seen) time.dateTime = row.first_seen;
  const metrics = element("div", undefined, "detail-stats");
  const burst = (Date.parse(row.last_seen) - Date.parse(row.first_seen)) / 1000;
  for (const [value, label] of [[number(row.site_count), "Distinct sites"], [duration(burst), "Burst duration"],
      [number(row.suffix_count), "Public suffixes"]]) {
    const stat = element("div");
    stat.append(element("strong", value), element("small", label));
    metrics.append(stat);
  }
  const examples = section("Example domains");
  const list = document.createElement("ul");
  for (const domain of row.sample_sites ?? []) {
    const item = document.createElement("li");
    item.append(element("code", domain));
    list.append(item);
  }
  examples.append(list);
  const review = row.review;
  const reviewSection = section("Groq review", review ? review.reason :
    status(row) === "pending" ? "Awaiting an AI verdict." : "This campaign was shortlisted by Spark.");
  if (review) {
    reviewSection.classList.add("review-note");
    reviewSection.append(element("p", review.model + " · " + number(review.model_calls) + " calls · Evidence " +
      (review.evidence_ids ?? []).join(", ")));
    if (review.previous_snapshot) reviewSection.append(element("p", "This verdict used an earlier evidence snapshot."));
    reviewSection.append(element("p", "Certificate evidence supports a coordination assessment. Operator and phishing status are unverified."));
  }
  panel.replaceChildren(header, time, element("code", row.pattern, "pattern"), metrics);
  if (review || !row.investigation) panel.append(reviewSection);
  if (row.investigation) {
    const investigation = row.investigation;
    const states = {ready: "Ready to review evidence", submitting: "Submitting Spark job",
      waiting_for_spark: "Waiting for Spark", waiting_for_model: "Waiting for Gemini",
      complete: "Investigation complete"};
    const jobs = {pattern_history: "Pattern history", related_bursts: "Related bursts",
      backtest_detector: "Detector backtest"};
    const details = section(investigation.model ? "Gemini investigation" : "Investigation",
      states[investigation.status]);
    if (investigation.provider_status) details.append(element("p", investigation.provider_status));
    for (const step of investigation.steps) {
      const {request, result, error} = step;
      details.append(element("p", jobs[request.job] + " · " + request.start + " to " + request.end));
      details.append(element("p", request.reason));
      if (result) {
        details.append(element("p", number(result.group_count) + " result groups across " +
          number(result.covered_dates.length) + " covered days. Missing: " +
          (result.missing_dates.join(", ") || "none") + "."));
        if (result.partially_covered_dates?.length) {
          details.append(element("p", "Partial coverage: " + result.partially_covered_dates.join(", ") + "."));
        }
      }
      if (error) details.append(element("p", "Spark evidence unavailable · " + error));
    }
    if (investigation.verdict) {
      details.append(element("p", labels[investigation.verdict.verdict] + " · " +
        investigation.verdict.reason));
      details.append(element("p", investigation.verdict.uncertainty));
    }
    panel.append(details);
  }
  const history = review?.pattern_history?.nonzero_days ?? row.history;
  if (Array.isArray(history)) {
    const count = history.reduce((total, day) => total + day.daily_sites, 0);
    const days = review?.pattern_history?.days ?? row.history_days;
    panel.append(section("Pattern history", number(count) + " matching sites across " + number(days) +
      (days === 1 ? " prior day." : " prior days.")));
  }
  if (list.children.length) panel.append(examples);
}

for (const id of ["search", "source", "review-status"]) {
  byId(id).addEventListener(id === "search" ? "input" : "change", () => { page = 0; renderList(); });
}
byId("reset-filters").addEventListener("click", () => {
  byId("search").value = "";
  byId("source").value = byId("review-status").value = "all";
  page = 0;
  renderList();
  byId("search").focus();
});
byId("previous").addEventListener("click", () => { page -= 1; renderList(); });
byId("next").addEventListener("click", () => { page += 1; renderList(); });
for (const link of document.querySelectorAll(".nav-link")) {
  link.addEventListener("click", () => {
    for (const item of document.querySelectorAll(".nav-link")) item.classList.toggle("active", item === link);
  });
}

async function refresh() {
  try {
    const response = await fetch("/api/dashboard", {cache: "no-store"});
    if (!response.ok) throw new Error("Dashboard API unavailable");
    const next = await response.text();
    if (next !== signature) {
      snapshot = JSON.parse(next);
      signature = next;
      if (!selected) selected = snapshot.campaigns.find((row) => row.review)?.campaign_id;
      renderSummary();
      renderList();
    } else {
      showFeed(snapshot.live.status);
    }
  } catch {
    showFeed("unavailable");
    if (!snapshot) {
      byId("empty").hidden = false;
      setText("empty", "Campaign data is temporarily unavailable. Reconnecting automatically.");
    }
  } finally {
    setTimeout(refresh, 5000);
  }
}
refresh();
