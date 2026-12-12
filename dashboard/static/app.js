"use strict";

const byId = (id) => document.getElementById(id);
const number = (value) => new Intl.NumberFormat("en-US").format(value ?? 0);
const utc = (value, options) => value ? new Intl.DateTimeFormat("en-US", {
  timeZone: "UTC", ...options,
}).format(new Date(value)) : "—";
const dateLabel = (value) => utc(value, {month: "short", day: "numeric", year: "numeric"});
const timeLabel = (value) => utc(value, {hour: "2-digit", minute: "2-digit", second: "2-digit", hourCycle: "h23"});
const shortTime = (value) => utc(value, {hour: "2-digit", minute: "2-digit", hourCycle: "h23"});
const pageSize = 10;
const labels = {likely_coordinated: "Likely coordinated", needs_review: "Coordination unclear",
  weak_evidence: "Weak coordination evidence", pending: "Awaiting automated review", candidate: "Shared naming pattern"};
const feeds = {connected: "Live feed connected", waiting: "Historical snapshot", stale: "Live feed delayed",
  unavailable: "Live feed unavailable"};
let dashboard;
let triage;
let inspection;
let signature;
let page = 0;
const route = new URLSearchParams(location.search);
const requestedView = route.get("view");
const implicitSearch = route.has("domain") || route.has("brand") ||
  (route.get("source") === "historical" && route.get("type") === "domain");
const view = ["inbox", "search", "data", "pipeline", "watchlist"].includes(requestedView) ? requestedView :
  implicitSearch ? "search" : route.has("alert") || route.has("status") || route.has("type") || route.has("source") ?
    "inbox" : "overview";
let query = route.get("domain") ?? route.get("brand") ?? "";
let workflow = ["investigating", "resolved"].includes(route.get("status")) ? route.get("status") : "new";
if (route.has("alert")) inspection = {key: route.get("alert")};
byId("search").value = query;
if (["domain", "campaign"].includes(route.get("type"))) byId("kind").value = route.get("type");
if (["live", "historical", "all"].includes(route.get("source"))) byId("source").value = route.get("source");
else if (view === "search" || workflow !== "new") byId("source").value = "all";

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
  return row.investigation?.verdict?.verdict ?? row.review?.verdict ?? row.assessment ??
    (row.selected_for_review || row.source === "live" ? "pending" : "candidate");
}

function badge(row) {
  const [label, state] = signal(row);
  const automated = row.investigation?.verdict || row.review || row.assessment;
  return element("span", automated ? "Automated: " + label.toLowerCase() : label, "badge " + state);
}

function sameHourMatches(result) {
  return (result?.rows ?? []).filter((item) => item.same_utc_hour_sites > 0)
    .sort((a, b) => b.same_utc_hour_sites - a.same_utc_hour_sites);
}

function signal(row) {
  if (row.domain) {
    if (row.campaigns.length) return ["Campaign evidence", "linked"];
    return [priority(row) === 2 ? "Credential-themed name" : "Brand lookalike", "domain"];
  }
  return {
    likely_coordinated: ["Coordination suspected", "likely_coordinated"],
    needs_review: ["Coordination unclear", "needs_review"],
    weak_evidence: ["Weak coordination signal", "weak_evidence"],
    pending: ["Awaiting automated review", "pending"],
    candidate: ["Shared naming pattern", "candidate"],
  }[status(row)] ?? ["Shared naming pattern", "candidate"];
}

function showFeed(mode) {
  const node = byId("feed-status");
  if (node.classList.contains(mode)) return;
  node.className = "feed " + mode;
  node.replaceChildren(element("span"), document.createTextNode(feeds[mode] ?? "Connecting"));
}

function campaignHours(rows, through) {
  const endpoint = Date.parse(through);
  if (!Number.isFinite(endpoint)) return [];
  const hour = 60 * 60 * 1000;
  const start = Math.floor(endpoint / hour) * hour - 11 * hour;
  const bins = Array.from({length: 12}, (_, index) => ({stamp: new Date(start + index * hour), count: 0}));
  for (const row of rows) {
    const index = Math.floor((Date.parse(row.first_seen) - start) / hour);
    if (index >= 0 && index < bins.length) bins[index].count += 1;
  }
  return bins;
}

function renderActivity(rows, through) {
  const bins = campaignHours(rows, through);
  const chart = byId("activity-chart");
  chart.hidden = !bins.length;
  byId("chart-empty").hidden = !chart.hidden;
  if (chart.hidden) return;
  const peak = Math.max(1, ...bins.map((bin) => bin.count));
  setText("chart-peak", number(peak));
  const bars = [];
  const times = [];
  bins.forEach(({stamp, count}, index) => {
    const time = shortTime(stamp);
    const bin = element("div", undefined, "chart-bin");
    bin.title = dateLabel(stamp) + " " + time + " UTC · " + number(count) + " candidates";
    bin.setAttribute("role", "listitem");
    bin.setAttribute("aria-label", bin.title);
    const bar = element("span", undefined, "bar");
    bar.style.height = (100 * count / peak) + "%";
    bin.append(bar);
    bars.push(bin);
    times.push(element("span", index % 2 === 0 ? time : ""));
  });
  byId("chart-bars").replaceChildren(...bars);
  byId("chart-labels").replaceChildren(...times);
}

function queueCounts(alerts) {
  return {
    new: alerts.filter((row) => row.analystCase.state === "new" && row.source === "live").length,
    investigating: alerts.filter((row) => row.analystCase.state === "investigating").length,
    resolved: alerts.filter((row) => row.analystCase.state === "resolved").length,
  };
}

function renderOperations() {
  const alerts = listedAlerts();
  const campaignBins = campaignHours(dashboard.campaigns.filter((row) => row.source === "live"),
    dashboard.live.data_through);
  const peak = Math.max(1, ...campaignBins.map((bin) => bin.count));
  setText("pulse-total", campaignBins.length ? number(campaignBins.reduce((sum, bin) => sum + bin.count, 0)) : "—");
  setText("pulse-label", "published campaigns");
  byId("pulse-chart").hidden = !campaignBins.length;
  byId("pulse-empty").hidden = Boolean(campaignBins.length);
  byId("pulse-chart").replaceChildren(...campaignBins.map(({stamp, count}, index) => {
    const bar = element("div", undefined, "pulse-bin");
    const time = shortTime(stamp);
    bar.tabIndex = 0;
    bar.title = dateLabel(stamp) + " · " + time + " UTC · " + number(count) + " campaigns";
    bar.setAttribute("aria-label", bar.title);
    const fill = element("i");
    fill.style.setProperty("--level", (100 * count / peak) + "%");
    bar.append(element("strong", number(count)), fill, element("small", index % 2 === 0 || index === 11 ? time : ""));
    return bar;
  }));

  for (const [state, count] of Object.entries(queueCounts(alerts))) setText("overview-" + state, number(count));
  const records = alerts.filter((row) => row.source === "live")
    .sort((a, b) => (lastSeen(b) ?? "").localeCompare(lastSeen(a) ?? "")).slice(0, 4);
  byId("recent-alert-empty").hidden = Boolean(records.length);
  byId("recent-alert-rows").replaceChildren(...records.map((row) => {
    const link = element("a", undefined, "recent-alert");
    link.href = "/?" + new URLSearchParams({view: "inbox", alert: itemKey(row)});
    const identity = element("div", undefined, "recent-identity");
    identity.append(element("strong", row.domain ?? row.brand + " lookalike campaign"),
      element("small", contextLine(row)));
    const [label, type] = signal(row);
    const time = element("time", lastSeen(row) ? shortTime(lastSeen(row)) + " UTC" : "—");
    if (lastSeen(row)) time.dateTime = lastSeen(row);
    link.append(element("span", row.brand.slice(0, 2).toUpperCase(), "recent-mark"), identity,
      element("span", label, "badge " + type), time);
    return link;
  }));
}

function renderSummary() {
  const {metrics, live, campaigns} = dashboard;
  showFeed(live.status);
  if (view === "overview") renderOperations();
  if (view !== "data") return;
  const current = campaigns.filter((row) => row.source === "live");
  const historical = campaigns.filter((row) => row.source === "historical");
  const reviewed = historical.filter((row) => row.review);
  const completed = current.filter((row) => row.investigation?.status === "complete" && row.investigation.verdict);
  const pending = current.length - completed.length;
  const waitingForSpark = current.filter((row) =>
    ["waiting_for_spark", "submitting"].includes(row.investigation?.status));
  const waitingForModel = current.filter((row) => row.investigation?.status === "waiting_for_model");
  const model = current.find((row) => row.investigation?.model)?.investigation.model;
  const providerStatus = waitingForModel.find((row) => row.investigation.provider_status)?.investigation.provider_status;
  const calls = reviewed.reduce((count, row) => count + (row.review.model_calls ?? 0), 0);
  setText("feed-caption", live.data_through ? dateLabel(live.data_through) + " · " +
    shortTime(live.data_through) + " UTC" : "Awaiting live data");
  setText("coverage-description", dashboard.domain_feed.published ?
    "Live campaigns and individual domain alerts are published. The dashboard also reads any imported historical runs." :
    "The current live feed publishes campaigns. The updated publisher is required for individual domain alerts. Domain search can use any hostnames already included as campaign evidence.");
  setText("stat-campaigns", number(current.length));
  const brands = new Set(current.map((row) => row.brand)).size;
  setText("stat-brands", number(brands) + (brands === 1 ? " monitored brand" : " monitored brands"));
  setText("stat-reviewed", number(completed.length));
  setText("stat-reviewed-note", "Of " + number(current.length) + " live candidates");
  setText("stat-pending", number(pending));
  setText("stat-pending-note", "Across the investigation queue");
  setText("stat-tiles", live.processed_tiles == null ? "—" : number(live.processed_tiles));
  setText("queue-model", model === "gemini-3.5-flash-lite" ? "Gemini 3.5 Flash-Lite" : model ?? "Live reviewer");
  setText("queue-ready", number(pending - waitingForSpark.length - waitingForModel.length));
  setText("queue-spark", number(waitingForSpark.length));
  setText("queue-wait-model", number(waitingForModel.length));
  const queueNotice = live.investigations_unavailable ? "Investigation feed unavailable · Retrying" :
    providerStatus ? providerStatus + " · Automatic retry" : "";
  byId("queue-notice").hidden = !queueNotice;
  setText("queue-notice", queueNotice);
  renderActivity(current, live.data_through);

  byId("pipeline").hidden = !dashboard.run_id;
  if (!dashboard.run_id) return;
  setText("pipeline-caption", "NYU Dataproc · " + dateLabel(metrics.target_date) + " UTC");
  const stages = [["Target-day rows", metrics.target_domain_rows], ["Unique sites", metrics.target_unique_sites],
    ["Matched sites", metrics.target_suspicious_sites], ["Shortlisted", metrics.shortlisted_campaigns],
    ["Historical reviews", reviewed.length]];
  byId("pipeline-stages").replaceChildren(...stages.map(([label, value]) => {
    const card = element("article", undefined, "pipeline-item");
    card.append(element("strong", number(value)), element("span", label));
    return card;
  }));
  setText("pipeline-foot", number(metrics.history_domain_rows) + " prior-day rows for the baseline · " +
    duration(metrics.elapsed_seconds_before_queue_export) + " before queue export · " +
    number(calls) + (calls === 1 ? " Groq call" : " Groq calls"));
}

function listedAlerts() {
  return [...triage.campaigns.filter((row) => !row.allowedSites || row.shownSites.length ||
    row.allowedSites < row.site_count), ...Array.from(triage.domains.values()).filter((row) =>
    (!row.isAllowlisted || (view === "inbox" && row.analystCase.state !== "new")) &&
    (row.standalone || row.analystCase.state !== "new" || view === "search"))];
}

function lastSeen(row) {
  return row.last_seen ?? row.first_seen ?? row.campaigns?.[0]?.last_seen;
}

function priority(row) {
  if (row.domain) {
    return /(?:^|-)(?:login|auth|verify|secure|wallet|account|billing|payment|signin)(?:-|$)/
      .test(row.pattern ?? "") ? 2 : 1;
  }
  return {likely_coordinated: 5, needs_review: 4, pending: 3, candidate: 1, weak_evidence: 0}[status(row)] ?? 0;
}

function contextLine(row) {
  if (row.domain) return row.campaigns.length ? "Domain in campaign evidence" : "Individual domain";
  return row.pattern === "{brand}" ? "Exact brand name on multiple domains" : "Shared naming pattern";
}

function sourceLabel(row) {
  return {live: "Live certificate feed", historical: "Historical data", saved: "Saved evidence"}[row.source];
}

function renderList() {
  if (!dashboard) return;
  const text = query.toLowerCase();
  const domain = parseDomain(query);
  const official = domain ? officialBrands(domain) : [];
  const source = byId("source").value;
  const kind = byId("kind").value;
  if (!["inbox", "search"].includes(view)) {
    renderView();
    return;
  }
  const all = listedAlerts();
  const inSource = (row) => source === "all" || row.source === source ||
    (source === "historical" && row.source === "saved");
  const matches = (row) => {
    if (!text) return true;
    if (official.includes(brandKey(row.brand)) || brandKey(row.brand) === text) return true;
    if (domain) return row.domain === domain || row.shownSites?.includes(domain);
    return [row.brand, row.domain ?? "", row.pattern ?? "", ...(row.shownSites ?? [])]
      .some((value) => value.toLowerCase().includes(text));
  };
  const records = (view === "search" && !query ? [] : all).filter((row) =>
    inSource(row) && (view === "search" ? matches(row) : row.analystCase.state === workflow) &&
    (kind === "all" || kind === (row.domain ? "domain" : "campaign")));
  const byPriority = byId("sort").value === "priority";
  records.sort((a, b) => (view === "search" && domain ?
    Number(b.domain === domain) - Number(a.domain === domain) : 0) ||
    (byPriority ? priority(b) - priority(a) : 0) ||
    (lastSeen(b) ?? "").localeCompare(lastSeen(a) ?? "") || itemKey(a).localeCompare(itemKey(b)));
  if (view === "inbox") {
    const counts = queueCounts(all);
    for (const button of document.querySelectorAll("[data-state]")) {
      const state = button.dataset.state;
      button.setAttribute("aria-pressed", state === workflow);
      setText("count-" + state, number(counts[state]));
    }
  }
  const total = records.length;
  const pageCount = Math.max(1, Math.ceil(total / pageSize));
  page = Math.min(page, pageCount - 1);
  const rows = records.slice(page * pageSize, (page + 1) * pageSize).map((row) => {
    const tr = element("tr");
    const key = itemKey(row);
    const title = element("td");
    const url = new URL(location.href);
    url.searchParams.set("alert", key);
    const link = element("a", row.domain ?? row.brand + " lookalike campaign", "campaign-button");
    link.href = url.pathname + url.search;
    link.append(element("small", contextLine(row)));
    link.addEventListener("click", (event) => {
      if (event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
      event.preventDefault();
      inspect({key});
    });
    title.append(link);
    const [label, type] = signal(row);
    const assessment = element("td");
    const outcome = row.analystCase.outcome;
    assessment.append(element("span", outcome ? outcomeLabels[outcome] : label,
      "badge " + (outcome ?? type)));
    const count = element("td", row.domain ? "1" : number(row.site_count), "count-cell");
    const seen = element("td", lastSeen(row) ?
      dateLabel(lastSeen(row)).replace(/, \d{4}$/, "") + " · " + shortTime(lastSeen(row)) : "—", "seen");
    tr.append(title, element("td", row.brand), assessment, count, seen);
    return tr;
  });
  byId("campaign-rows").replaceChildren(...rows);
  setText("campaign-heading", view === "search" ? "Search results" :
    {new: "New alerts", investigating: "In progress", resolved: "Resolved alerts"}[workflow]);
  setText("list-subtitle", view === "search" && query ? number(total) + " matches for “" + query + "”" :
    number(total) + (total === 1 ? " alert" : " alerts") + (view === "inbox" && workflow === "new" ? " to review" : ""));
  setText("page-label", total ? number(page * pageSize + 1) + "–" +
    number(Math.min((page + 1) * pageSize, total)) + " of " + number(total) : "0 alerts");
  byId("empty").hidden = Boolean(total);
  byId("empty").replaceChildren();
  if (!total) {
    const prompt = view === "search" && !query ? "Enter a domain or brand to search the available evidence." :
      query ? "No matching records in the selected sources." :
      workflow === "investigating" ? "No investigations in progress. Open a new alert to start one." :
      workflow === "resolved" ? "No resolved alerts in the selected sources." :
      "No new alerts match these filters.";
    byId("empty").append(element("strong", prompt));
  }
  byId("previous").disabled = page === 0;
  byId("next").disabled = page >= pageCount - 1;
  const defaultSource = view === "search" || workflow !== "new" ? "all" : "live";
  byId("reset-filters").hidden = kind === "all" && source === defaultSource && !query &&
    byId("sort").value === "priority";
  let message = "";
  if (domain && dashboard.analyst.allowlist.some((rule) => rule.domain === domain)) {
    message = "This hostname is allowlisted for at least one brand. Its suppressed matches are hidden.";
  } else if (official.length) {
    message = "Official domain in the watchlist. Results show lookalikes and campaigns for the associated brand.";
  } else if (domain && !records.length) {
    message = "No sightings in the available certificate evidence. Coverage is limited to published results.";
  }
  setText("lookup-message", message);
  byId("lookup-message").hidden = !message;
  const coverage = !dashboard.domain_feed.published ?
    "Live coverage currently includes campaigns. Individual domains can still be found in campaign evidence." :
    dashboard.domain_feed.truncated ? "The live feed includes the 500 most recent individual alerts." : "";
  setText("domain-coverage", source === "historical" && kind === "domain" && !total && !catalog.findings ?
    "A historical domain detection export has not been loaded." : coverage);
  byId("domain-coverage").hidden = !byId("domain-coverage").textContent || (source === "historical" && kind !== "domain");
  renderView();
}

function findAlert(key) {
  if (!key || !triage) return null;
  return key.startsWith("domain:") ? triage.domains.get(key.slice(7)) :
    triage.campaigns.find((row) => itemKey(row) === key);
}

function renderView() {
  const active = findAlert(inspection?.key);
  const alertOpen = Boolean(inspection);
  byId("case-view").hidden = !alertOpen;
  byId("operations-home").hidden = alertOpen || view !== "overview";
  byId("queue-view").hidden = alertOpen || !["inbox", "search"].includes(view);
  byId("watchlist-view").hidden = alertOpen || view !== "watchlist";
  byId("pipeline-view").hidden = alertOpen || view !== "pipeline";
  byId("coverage").hidden = alertOpen || view !== "data";
  byId("lookup-form").hidden = view !== "search";
  byId("workflow-tabs").hidden = view !== "inbox";
  byId("search-shortcut").hidden = view !== "inbox";
  setText("view-title", view === "search" ? "Domain search" : "Alert inbox");
  setText("view-description", view === "search" ?
    "Check a hostname or brand against individual sightings and related campaigns." :
    "Review domains and campaigns that may impersonate a monitored brand.");
  setText("case-back", inspection?.from ? "← Back to previous alert" :
    view === "search" ? "← Back to search results" : "← Back to inbox");
  for (const page of ["overview", "inbox", "search", "watchlist", "pipeline", "data"]) {
    const link = byId("nav-" + page);
    if (view === page) link.setAttribute("aria-current", "page");
    else link.removeAttribute("aria-current");
  }
  byId("manage-menu").classList.toggle("active", ["watchlist", "data"].includes(view));
  if (!alertOpen) return;
  if (!active) {
    byId("detail").replaceChildren(element("h2", "This alert is outside the available evidence."));
    byId("case-actions").replaceChildren();
  } else {
    if (active.domain) renderDomain(active);
    else renderDetail(active);
    renderActions(active);
  }
}

function section(title, text) {
  const node = element("div", undefined, "detail-section");
  node.append(element("h3", title));
  if (text) node.append(element("p", text));
  return node;
}

function domainList(row, open) {
  const names = row.shownSites ?? [];
  if (!names.length) return;
  const list = element("details", undefined, "domain-list");
  list.dataset.campaign = row.campaign_id;
  list.open = open;
  const total = number(names.length) + " of " + number(row.site_count) + " domains";
  list.append(element("summary", row.brand + " · " + total));
  if (row.matched_sites_through) {
    list.append(element("p", "Checkpoint export through " + dateLabel(row.matched_sites_through) + " · " +
      shortTime(row.matched_sites_through) + " UTC", "domain-source"));
  } else if (!row.matched_sites) {
    list.append(element("p", "This feed includes sample domains.", "domain-source"));
  }
  const search = element("input", undefined, "domain-search");
  search.type = "search";
  search.placeholder = "Filter " + row.brand + " domains";
  search.setAttribute("aria-label", search.placeholder);
  const items = element("ul", undefined, "domain-names");
  items.tabIndex = 0;
  items.setAttribute("aria-label", row.brand + " matched domains");
  const empty = element("p", "No domains match the filter.", "domain-source");
  empty.hidden = true;
  function filterNames() {
    const query = search.value.trim().toLowerCase();
    const matching = names.filter((name) => name.toLowerCase().includes(query));
    items.replaceChildren(...matching.map((name) => {
      const item = element("li");
      const control = element("button", name, "domain-link");
      control.type = "button";
      control.addEventListener("click", () => inspect({key: "domain:" + domainKey(row.brand, name)}));
      item.append(control);
      return item;
    }));
    empty.hidden = matching.length > 0;
    items.hidden = !empty.hidden;
  }
  search.addEventListener("input", filterNames);
  list.append(search, items, empty);
  filterNames();
  return list;
}

function renderDomains(row, panel) {
  const domains = section("Matched domains");
  const related = row.investigation?.steps?.find((step) => step.result?.job === "related_bursts")?.result;
  const peers = sameHourMatches(related).filter((match) => match.brand !== row.brand);
  const peer = peers.map((match) => triage.campaigns.find((candidate) =>
    candidate.source === "live" && candidate.brand === match.brand && candidate.pattern === row.pattern &&
    candidate.hour_utc === related.campaign_hour)).find((candidate) => candidate?.matched_sites?.length);
  for (const candidate of [row, peer]) {
    if (!candidate) continue;
    const list = domainList(candidate, candidate === row);
    if (!list) continue;
    if (candidate === peer) domains.append(element("p", "Compare the same pattern in the same UTC hour."));
    const previous = panel.querySelectorAll(".domain-list");
    const existing = Array.from(previous).find((node) => node.dataset.campaign === candidate.campaign_id);
    if (existing) {
      const filter = list.querySelector("input");
      list.open = existing.open;
      filter.value = existing.querySelector("input").value;
      filter.dispatchEvent(new Event("input"));
      list.querySelector("ul").scrollTop = existing.querySelector("ul").scrollTop;
    }
    domains.append(list);
  }
  if (row.allowedSites) domains.append(element("p", number(row.allowedSites) + " allowlisted " +
    (row.allowedSites === 1 ? "hostname hidden" : "hostnames hidden") + ". Detector counts include this evidence."));
  return domains.children.length > 1 ? domains : null;
}

function renderDetail(row) {
  const panel = byId("detail");
  if (!row) {
    panel.replaceChildren(element("div", "Select a detection to inspect its evidence.", "empty"));
    return;
  }
  const header = element("div", undefined, "detail-title");
  const title = element("div");
  const brandTitle = element("h2", row.brand + " lookalike campaign");
  brandTitle.tabIndex = -1;
  title.append(element("small", "Campaign · " + sourceLabel(row)), brandTitle);
  const watchlist = element("a", "Find brand in watchlist", "detail-link");
  watchlist.href = "/?" + new URLSearchParams({view: "watchlist", brand: row.brand});
  title.append(watchlist);
  header.append(title, badge(row));
  const time = element("time", row.first_seen ? "First seen " + dateLabel(row.first_seen) + " · " + timeLabel(row.first_seen) + " UTC" : "First observation unavailable");
  if (row.first_seen) time.dateTime = row.first_seen;
  const metrics = element("div", undefined, "detail-stats");
  const burst = (Date.parse(row.last_seen) - Date.parse(row.first_seen)) / 1000;
  for (const [value, label] of [[number(row.site_count), "Domains observed"], [duration(burst), "Observation window"],
      [number(row.suffix_count), "Domain suffixes"]]) {
    const stat = element("div");
    stat.append(element("strong", value), element("small", label));
    metrics.append(stat);
  }
  const activeDomainSearch = panel.contains(document.activeElement) &&
    document.activeElement.closest(".domain-list")?.dataset.campaign;
  const domains = renderDomains(row, panel);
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
  const why = section("Why it was flagged", row.pattern === "{brand}" ?
    "Several domains use the exact brand name on different internet suffixes. Legitimate regional sites can look the same in certificate records." :
    "Several domains matched this brand with a shared naming pattern in the same hour.");
  if (row.pattern && row.pattern !== "{brand}") why.append(element("code", row.pattern, "pattern"));
  why.classList.add("why-section");
  const analysis = element("details", undefined, "technical");
  analysis.open = panel.querySelector(".technical")?.open ?? false;
  analysis.append(element("summary", "Automated assessment and supporting queries"));
  panel.replaceChildren(header, time, why, metrics);
  if (domains) {
    panel.append(domains);
    if (activeDomainSearch) {
      Array.from(domains.querySelectorAll(".domain-list"))
        .find((node) => node.dataset.campaign === activeDomainSearch)?.querySelector("input").focus({preventScroll: true});
    }
  }
  if (review || (!row.investigation && !row.assessment_reason)) analysis.append(reviewSection);
  if (row.assessment_reason) analysis.append(section("Saved automated assessment", row.assessment_reason));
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
    const steps = investigation.steps ?? [];
    if (investigation.verdict && !steps.length) details.append(element("p", "No follow-up Spark query ran."));
    for (const step of steps) {
      const {request, result, error} = step;
      const evidence = element("div", undefined, "investigation-step");
      const dates = request.start === request.end ? request.start : request.start + " to " + request.end;
      evidence.append(element("p", jobs[request.job] ?? request.job, "step-title"),
        element("p", dates + " UTC", "step-meta"), element("p", request.reason));
      if (result) {
        const coverage = [number(result.covered_dates?.length) + " fully covered days"];
        if (result.partially_covered_dates?.length) coverage.push(number(result.partially_covered_dates.length) + " partially covered");
        if (result.missing_dates?.length) coverage.push(number(result.missing_dates.length) + " missing");
        if (result.job === "related_bursts" && result.campaign_hour) {
          const matches = sameHourMatches(result);
          const subject = matches.find((item) => item.brand === row.brand);
          const otherBrands = matches.filter((item) => item.brand !== row.brand);
          evidence.append(element("p", "Sites matching the pattern during the " +
            shortTime(result.campaign_hour) + " UTC hour", "step-title"));
          const counts = element("dl", undefined, "spark-counts");
          for (const match of [...(subject ? [subject] : []), ...otherBrands.slice(0, 4)]) {
            counts.append(element("dt", match.brand), element("dd", number(match.same_utc_hour_sites) + " sites"));
          }
          if (counts.children.length) evidence.append(counts);
          if (!otherBrands.length) evidence.append(element("p", "No other brands matched in this hour among returned rows."));
          if (otherBrands.length > 4) evidence.append(element("p", number(otherBrands.length - 4) + " more brands matched in the returned rows."));
        } else {
          evidence.append(element("p", number(result.group_count) + " matching result groups"));
        }
        if (result.group_count > (result.rows?.length ?? 0)) {
          evidence.append(element("p", `Spark returned ${number(result.rows?.length)} of ${number(result.group_count)} result rows.`, "step-meta"));
        }
        evidence.append(element("p", "Date coverage · " + coverage.join(" · "), "step-meta"));
      }
      if (error) evidence.append(element("p", "Spark evidence unavailable · " + error));
      details.append(evidence);
    }
    if (investigation.verdict) {
      const verdict = element("div", undefined, "verdict-note");
      verdict.append(element("strong", "Gemini assessment · " + labels[investigation.verdict.verdict]),
        element("p", investigation.verdict.reason), element("p", investigation.verdict.uncertainty));
      if (investigation.site_count && investigation.site_count !== row.site_count) {
        verdict.append(element("p", "Gemini reviewed an earlier snapshot of " + number(investigation.site_count) + " sites."));
      }
      details.append(verdict);
    }
    analysis.append(details);
  }
  const history = review?.pattern_history?.nonzero_days ?? row.history;
  if (Array.isArray(history)) {
    const count = history.reduce((total, day) => total + day.daily_sites, 0);
    const days = review?.pattern_history?.days ?? row.history_days;
    analysis.append(section("Pattern history", number(count) + " matching sites across " + number(days) +
      (days === 1 ? " prior day." : " prior days.")));
  }
  panel.append(analysis);
}

let analystRevision = 0;
let saving = false;
const allowance = byId("allowlist-dialog");
const allowForm = byId("allowlist-form");

function writeRoute(mode) {
  const url = new URL(location.href);
  for (const key of ["alert", "domain", "brand", "status", "type", "source"]) url.searchParams.delete(key);
  if (view === "search" || view === "inbox") url.searchParams.set("view", view);
  if (query) url.searchParams.set(parseDomain(query) ? "domain" : "brand", query);
  if (inspection) url.searchParams.set("alert", inspection.key);
  if (workflow !== "new") url.searchParams.set("status", workflow);
  if (byId("kind").value !== "all") url.searchParams.set("type", byId("kind").value);
  const defaultSource = view === "search" || workflow !== "new" ? "all" : "live";
  if (byId("source").value !== defaultSource) url.searchParams.set("source", byId("source").value);
  history[mode](null, "", url);
}

function inspect(target) {
  inspection = {...target, from: inspection};
  writeRoute("pushState");
  renderView();
  window.scrollTo(0, 0);
  byId("detail").querySelector("h2")?.focus({preventScroll: true});
}

function returnToList() {
  inspection = inspection?.from;
  writeRoute("replaceState");
  renderList();
  window.scrollTo(0, 0);
  (inspection ? byId("detail").querySelector("h2") : byId("view-title"))?.focus({preventScroll: true});
}
byId("view-title").tabIndex = -1;
byId("case-back").addEventListener("click", returnToList);
window.addEventListener("popstate", () => {
  const key = new URLSearchParams(location.search).get("alert");
  inspection = key ? {key} : null;
  if (dashboard) renderView();
});

function actionButton(label, action) {
  const button = element("button", label);
  button.type = "button";
  button.addEventListener("click", action);
  return button;
}

async function saveDecision(path, data, messageId) {
  if (saving) return false;
  saving = true;
  const message = byId(messageId);
  if (message) message.textContent = "Saving…";
  try {
    const response = await fetch(path, {
      method: "POST", headers: {"Content-Type": "application/json"}, body: JSON.stringify(data),
    });
    const result = await response.json();
    if (!response.ok) throw new Error(result.error ?? "Could not save the decision.");
    analystRevision += 1;
    dashboard.analyst = result;
    triage = buildTriage(dashboard);
    renderList();
    if (allowance.open) renderAllowlist();
    return true;
  } catch (error) {
    const notice = byId(messageId);
    if (notice) notice.textContent = error.message;
    return false;
  } finally {
    saving = false;
  }
}

const outcomeDialog = byId("outcome-dialog");
const outcomeForm = byId("outcome-form");
let outcomeAlert;

function captureEvidence(row) {
  const assessment = row.investigation?.verdict ?? row.review;
  return Object.fromEntries(Object.entries({
    brand: row.brand, domain: row.domain, campaign_id: row.campaign_id, pattern: row.pattern?.slice(0, 253),
    match_method: row.match_method, first_seen: row.first_seen, last_seen: row.last_seen,
    site_count: row.site_count, suffix_count: row.suffix_count, observed_hours: row.observed_hours,
    sample_sites: row.shownSites?.slice(0, 20),
    assessment: assessment?.verdict ?? row.assessment,
    assessment_reason: assessment?.reason?.slice(0, 1600) ?? row.assessment_reason,
  }).filter(([, value]) => value !== undefined));
}

async function updateCase(row, state, outcome, note, messageId = "case-message") {
  return saveDecision("/api/cases", {item: itemKey(row), state, outcome, note, evidence: captureEvidence(row)}, messageId);
}

function openOutcome(row) {
  outcomeAlert = row;
  outcomeForm.reset();
  setText("outcome-error", "");
  setText("outcome-target", row.domain ?? row.brand + " lookalike campaign");
  outcomeDialog.showModal();
  byId("outcome").focus();
}
byId("close-outcome").addEventListener("click", () => outcomeDialog.close());
outcomeForm.addEventListener("submit", async (event) => {
  event.preventDefault();
  if (await updateCase(outcomeAlert, "resolved", byId("outcome").value,
    byId("outcome-note").value, "outcome-error")) outcomeDialog.close();
});

function renderActions(row) {
  const {state, outcome, events} = row.analystCase;
  const panel = element("section", undefined, "panel decision-panel");
  const title = element("header", undefined, "decision-heading");
  title.append(element("h2", "Analyst decision"), element("span", caseLabels[state], "case-state " + state));
  panel.append(title);
  if (outcome) panel.append(element("p", outcomeLabels[outcome], "decision-outcome"));
  if (row.isAllowlisted) panel.append(element("p", "This hostname is allowlisted for " + row.brand + "."));
  const buttons = element("div", undefined, "decision-buttons");
  if (state === "new") {
    const start = actionButton("Start investigation", () => updateCase(row, "investigating"));
    start.className = "primary-button";
    buttons.append(start);
  } else if (state === "resolved") {
    buttons.append(actionButton("Reopen investigation", () => updateCase(row, "investigating")));
  }
  if (state !== "resolved") {
    const resolve = actionButton("Resolve alert", () => openOutcome(row));
    if (state === "investigating") resolve.className = "primary-button";
    buttons.append(resolve);
  }
  if (row.domain && !row.isAllowlisted)
    buttons.append(actionButton("Allowlist hostname", () => openAllowlist(row)));
  const message = element("p");
  message.id = "case-message";
  message.setAttribute("role", "status");
  panel.append(buttons, message);

  const activity = element("section", undefined, "panel decision-panel activity-panel");
  activity.append(element("h2", "Decision history"));
  if (!events.length) activity.append(element("p", state === "resolved" ?
    "Previously marked reviewed." : "No analyst decisions have been recorded."));
  else {
    const list = element("ol");
    for (const event of events) {
      const item = element("li");
      item.append(element("strong", event.outcome ? outcomeLabels[event.outcome] : caseLabels[event.state]),
        element("small", dateLabel(event.at) + " · " + shortTime(event.at) + " UTC"));
      if (event.note) item.append(element("p", event.note));
      list.append(item);
    }
    activity.append(list);
  }
  byId("case-actions").replaceChildren(panel, activity);
}

function renderDomain(row) {
  const panel = byId("detail");
  const title = element("h2", row.domain);
  title.tabIndex = -1;
  const heading = element("div", undefined, "domain-heading");
  heading.append(element("small", row.brand + " · " + sourceLabel(row)), title);
  const facts = section("Why it was flagged", row.match_method ?
    "Brand lookalike identified by the historical detector (" + row.match_method.replaceAll("_", " ") + ")." :
    "This hostname resembles " + row.brand + " in certificate records. Review the naming pattern and related alerts to determine what it means.");
  facts.classList.add("why-section");
  if (row.pattern) facts.append(element("code", row.pattern, "pattern"));
  if (row.first_seen) facts.append(element("p", "First seen " + dateLabel(row.first_seen) + " · " +
    timeLabel(row.first_seen) + " UTC"));
  if (row.last_seen && row.last_seen !== row.first_seen) facts.append(element("p", "Last seen " +
    dateLabel(row.last_seen) + " · " + timeLabel(row.last_seen) + " UTC"));
  if (row.observed_hours) facts.append(element("p", "Observed in " + number(row.observed_hours) +
    (row.observed_hours === 1 ? " UTC hour." : " UTC hours.")));
  const context = section("Campaign context");
  const direct = row.campaigns;
  const similar = row.pattern ? triage.campaigns.filter((candidate) => candidate.brand === row.brand &&
    candidate.pattern === row.pattern && !direct.includes(candidate) && candidate.shownSites.length) : [];
  if (!direct.length) context.append(element("p", "No published campaign includes this hostname."));
  for (const [label, candidates] of [["Contains this hostname", direct], ["Same brand and pattern", similar]]) {
    if (!candidates.length) continue;
    context.append(element("p", label, "step-title"));
    const list = element("ul", undefined, "related-campaigns");
    for (const candidate of candidates.slice(0, 5)) {
      const item = element("li");
      item.append(actionButton(dateLabel(candidate.first_seen) + " · " + shortTime(candidate.first_seen) +
        " UTC · " + number(candidate.site_count) + " sites", () => inspect({key: "campaign:" + candidate.campaign_id})));
      list.append(item);
    }
    context.append(list);
  }
  panel.replaceChildren(heading, facts, context);
}

function renderAllowlist() {
  const list = byId("allowlist-rules");
  const rows = dashboard?.analyst.allowlist ?? [];
  if (!dashboard || !rows.length) {
    list.replaceChildren(element("p", dashboard ? "No domains have been allowlisted." : "Connecting to the workspace…"));
    return;
  }
  const names = new Map(catalog.brands.map((row) => [brandKey(row.brand), row.brand]));
  list.replaceChildren(...rows.map((rule) => {
    const item = element("div", undefined, "allow-rule");
    const text = element("div");
    text.append(element("strong", rule.domain), element("p", (names.get(rule.brand) ?? rule.brand) + " · " + rule.reason));
    const remove = actionButton("Remove", async () => {
      remove.disabled = true;
      if (await saveDecision("/api/allowlist", {...rule, action: "remove"}, "allowlist-message"))
        setText("allowlist-message", "Rule removed. The hostname can appear in detections again.");
      remove.disabled = false;
    });
    remove.setAttribute("aria-label", "Remove " + rule.domain + " for " + (names.get(rule.brand) ?? rule.brand));
    item.append(text, remove);
    return item;
  }));
}

function openAllowlist(row) {
  allowForm.reset();
  byId("allow-brand").value = row?.brand ?? "";
  byId("allow-domain").value = row?.domain ?? "";
  setText("allowlist-message", "");
  renderAllowlist();
  allowance.showModal();
  byId(row ? "allow-reason" : "allow-brand").focus();
}

const manageMenu = byId("manage-menu");
byId("show-allowlist").addEventListener("click", () => {
  manageMenu.open = false;
  openAllowlist();
});
document.addEventListener("click", (event) => {
  if (!manageMenu.contains(event.target)) manageMenu.open = false;
});
manageMenu.addEventListener("keydown", (event) => {
  if (event.key === "Escape" && manageMenu.open) {
    manageMenu.open = false;
    manageMenu.querySelector("summary").focus();
  }
});
byId("close-allowlist").addEventListener("click", () => allowance.close());
allowance.addEventListener("close", () => {
  if (inspection && dashboard && !findAlert(inspection.key)) returnToList();
});
byId("monitored-brands").replaceChildren(...watchlistBrands().map((row) => new Option(row.brand)));
allowForm.addEventListener("submit", async (event) => {
  event.preventDefault();
  if (!dashboard) {
    setText("allowlist-message", "Wait for the workspace to connect.");
    return;
  }
  const domain = parseDomain(byId("allow-domain").value.trim());
  if (!domain) {
    setText("allowlist-message", "Enter a hostname such as example.com.");
    return;
  }
  const brand = byId("allow-brand").value;
  const reason = byId("allow-reason").value;
  if (await saveDecision("/api/allowlist", {brand, domain, reason, action: "add"}, "allowlist-message")) {
    allowForm.reset();
    setText("allowlist-message", domain + " is now allowlisted for " + brand.trim() + ".");
  }
});

function applySearch() {
  query = byId("search").value.trim();
  page = 0;
  writeRoute("replaceState");
  renderList();
}

byId("lookup-form").addEventListener("submit", (event) => {
  event.preventDefault();
  applySearch();
});
byId("search").addEventListener("search", () => {
  if (!byId("search").value && query) applySearch();
});
for (const id of ["source", "kind", "sort"]) {
  byId(id).addEventListener("change", () => {
    page = 0;
    writeRoute("replaceState");
    renderList();
  });
}
for (const button of document.querySelectorAll("[data-state]")) {
  button.addEventListener("click", () => {
    workflow = button.dataset.state;
    byId("source").value = workflow === "new" ? "live" : "all";
    page = 0;
    writeRoute("replaceState");
    renderList();
  });
}
byId("reset-filters").addEventListener("click", () => {
  byId("search").value = "";
  byId("kind").value = "all";
  byId("sort").value = "priority";
  byId("source").value = view === "search" || workflow !== "new" ? "all" : "live";
  applySearch();
  if (view === "search") byId("search").focus();
});
byId("previous").addEventListener("click", () => { page -= 1; renderList(); });
byId("next").addEventListener("click", () => { page += 1; renderList(); });
if (location.hash === "#allowlist") openAllowlist();
renderView();
startWorkspacePages(view, route);

async function refresh() {
  const revision = analystRevision;
  try {
    const response = await fetch("/api/dashboard", {cache: "no-store"});
    if (!response.ok) throw new Error("Dashboard API unavailable");
    const next = await response.text();
    if (revision !== analystRevision) return;
    if (next !== signature) {
      dashboard = JSON.parse(next);
      signature = next;
      triage = buildTriage(dashboard);
      renderSummary();
      renderList();
      if (allowance.open && !allowance.querySelector("#allowlist-rules :focus")) renderAllowlist();
    } else {
      showFeed(dashboard.live.status);
    }
  } catch {
    showFeed("unavailable");
    if (!dashboard && view === "overview") {
      byId("pulse-chart").hidden = true;
      byId("pulse-empty").hidden = false;
      setText("pulse-empty", "Campaign data is unavailable. Retrying…");
    } else if (!dashboard) {
      byId("empty").hidden = false;
      setText("empty", "Detection data is temporarily unavailable. Reconnecting automatically.");
    }
  } finally {
    setTimeout(refresh, 5000);
  }
}
refresh();
