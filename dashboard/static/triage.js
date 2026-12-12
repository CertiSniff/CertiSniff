"use strict";

const catalog = typeof snapshot === "undefined" ? {brands: [], findings: null} : snapshot;
const brandKey = (brand) => brand.trim().toLowerCase();
const domainKey = (brand, domain) => brandKey(brand) + "|" + domain.toLowerCase().replace(/\.$/, "");
const caseLabels = {new: "New", investigating: "Investigating", resolved: "Resolved"};
const outcomeLabels = {suspicious: "Suspicious activity", legitimate: "Legitimate activity",
  inconclusive: "Insufficient evidence"};
const itemKey = (row) => row.domain ? "domain:" + domainKey(row.brand, row.domain) : "campaign:" + row.campaign_id;

function parseDomain(value) {
  if (!value.includes(".") || /[\\\s]/.test(value)) return null;
  try {
    const url = new URL(/^[a-z][a-z0-9+.-]*:\/\//i.test(value) ? value : "https://" + value);
    if (!["http:", "https:"].includes(url.protocol) || url.username || url.password || !url.hostname.includes("."))
      return null;
    return url.hostname.replace(/\.$/, "");
  } catch {
    return null;
  }
}

function domainNames(row) {
  return [...new Set([...(row.matched_sites ?? []), ...(row.sample_sites ?? [])])];
}

function buildTriage(payload) {
  const allowlist = new Set(payload.analyst.allowlist.map(({brand, domain}) => domainKey(brand, domain)));
  const reviewed = new Set(payload.analyst.reviewed);
  const cases = payload.analyst.cases ?? {};
  const caseFor = (row) => cases[itemKey(row)] ?? (reviewed.has(itemKey(row)) ?
    {state: "resolved", events: []} : {state: "new", events: []});
  const allowed = (brand, domain) => allowlist.has(domainKey(brand, domain));
  const latest = new Map(payload.campaigns.map((row) => [itemKey(row), row]));
  for (const [key, saved] of Object.entries(cases)) {
    if (key.startsWith("campaign:") && !latest.has(key))
      latest.set(key, {...saved.evidence, source: "saved", site_count: saved.evidence.site_count ?? 0});
  }
  const campaigns = Array.from(latest.values(), (row) => {
    const names = domainNames(row);
    const visible = names.filter((domain) => !allowed(row.brand, domain));
    return {...row, shownSites: visible, allowedSites: names.length - visible.length,
      analystCase: caseFor(row)};
  });
  const domains = new Map();
  function addDomain(row, campaign) {
    const key = domainKey(row.brand, row.domain);
    if (allowed(row.brand, row.domain) && row.source !== "saved") return;
    const existing = domains.get(key);
    if (!existing) {
      domains.set(key, {...row, campaigns: campaign ? [campaign] : [], analystCase: caseFor(row),
        isAllowlisted: allowed(row.brand, row.domain)});
      return;
    }
    if (campaign) existing.campaigns.push(campaign);
    if (row.source === "live") existing.source = "live";
    if (row.standalone) existing.standalone = true;
    if (row.first_seen && (!existing.first_seen || row.first_seen < existing.first_seen)) existing.first_seen = row.first_seen;
    if (row.last_seen && (!existing.last_seen || row.last_seen > existing.last_seen)) existing.last_seen = row.last_seen;
    if (row.match_method) existing.match_method = row.match_method;
  }

  for (const row of payload.domains) addDomain({...row, source: "live", standalone: true});
  for (const row of campaigns) {
    for (const domain of row.shownSites) {
      // A campaign's timestamps describe the group. They do not timestamp each sampled domain.
      addDomain({brand: row.brand, domain, pattern: row.pattern, source: row.source}, row);
    }
  }
  for (const row of catalog.findings?.rows ?? []) {
    addDomain({brand: row.brand, domain: row.name, match_method: row.match_method, source: "historical",
      first_seen: row.first_seen_in_window, standalone: true});
  }
  for (const [key, saved] of Object.entries(cases)) {
    if (key.startsWith("domain:") && !domains.has(key.slice(7)))
      addDomain({...saved.evidence, source: "saved", standalone: true});
  }
  return {allowed, domains, campaigns};
}

function officialBrands(domain) {
  return watchlistBrands().filter((row) => row.official_domains.split(";").some((name) => {
    const official = name.trim().toLowerCase();
    return official && (domain === official || domain.endsWith("." + official));
  })).map((row) => brandKey(row.brand));
}
