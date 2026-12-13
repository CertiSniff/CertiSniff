export type Source = "live" | "historical" | "saved";
export type Workflow = "new" | "investigating" | "resolved";
export type Outcome = "suspicious" | "legitimate" | "inconclusive";
export type Verdict = {
  verdict?: string;
  reason?: string;
  uncertainty?: string;
  model?: string;
  model_calls?: number;
  previous_snapshot?: boolean;
};
type InvestigationResult = {
  job?: string;
  campaign_hour?: string;
  group_count?: number;
  covered_dates?: string[];
  partially_covered_dates?: string[];
  missing_dates?: string[];
  rows?: {brand?: string; same_utc_hour_sites?: number}[];
};
export type Investigation = {
  status: string;
  model?: string;
  provider_status?: string;
  verdict?: Verdict;
  steps?: {request?: {job?: string; start?: string; end?: string; reason?: string}; result?: InvestigationResult; error?: string}[];
};

export interface Evidence {
  brand: string;
  first_seen?: string;
  last_seen?: string;
  pattern?: string;
  match_method?: string;
  observed_hours?: number;
  assessment?: string;
  assessment_reason?: string;
  campaign_id?: string;
  domain?: string;
  site_count?: number;
  suffix_count?: number;
  sample_sites?: string[];
  batch_run?: string;
  alias?: string;
  matched_token?: string;
  label_source?: string;
  context_signal?: boolean;
}
export interface Campaign extends Evidence {
  campaign_id: string;
  site_count: number;
  source: Source;
  matched_sites?: string[];
  matched_sites_through?: string;
  selected_for_review?: boolean;
  review?: Verdict;
  investigation?: Investigation;
  in_review_window?: boolean;
}
export interface Domain extends Evidence { domain: string }
export interface CaseEvent { state: Workflow; outcome?: Outcome; note: string; at: string }
export interface Case { state: Workflow; outcome?: Outcome; evidence?: Evidence; events: CaseEvent[] }
export interface Rule { brand: string; domain: string; reason: string }
export interface Analyst { allowlist: Rule[]; cases: Record<string, Case>; reviewed: string[] }
export interface Dashboard {
  campaigns: Campaign[];
  domains: Domain[];
  analyst: Analyst;
  domain_feed: { published: boolean; truncated: boolean };
  live: { status: string; data_through?: string; updated_at?: string; processed_tiles?: number;
    investigations_unavailable?: boolean; campaign_count?: number | null; retain_hours?: number | null;
    review_window_count?: number };
  metrics: Record<string, string | number>;
  run_id?: string;
}
export interface Brand { brand: string; bucket: string; official_domains: string; aliases: string; context_required?: string }
export interface Catalog {
  brands: Brand[];
  runs: {number: number; window: string; tiles: number; entries: number; certs: number; duration: string}[];
  findings: {rows: {name: string; brand: string; match_method?: string; first_seen_in_window?: string}[]; total: number} | null;
}
export interface BatchFinding {
  name: string;
  brand: string;
  alias?: string;
  matched_token?: string;
  match_method?: string;
  label_source?: string;
  context_signal?: number;
  first_seen_in_window?: string;
}
export interface BatchFindings {
  run: string | null;
  rows: BatchFinding[];
  total: number;
  page?: number;
}
export function batchDomain(row: BatchFinding, run: string): Domain {
  return {domain: row.name, brand: row.brand, batch_run: run, first_seen: row.first_seen_in_window,
    alias: row.alias, matched_token: row.matched_token, match_method: row.match_method,
    label_source: row.label_source, context_signal: row.context_signal == null ? undefined : Boolean(row.context_signal)};
}
export interface Batch { tiles?: number; finished_at?: string; parsed_rows?: number; cleaned_sites?: number; inserted_rows?: number; updated_rows?: number; seconds?: number }
export interface Telemetry {
  ingest: { status: string; entries_15m?: number; tiles_15m?: number; compressed_bytes_15m?: number; sampled_at?: string; last_uploaded_at?: string; intervals?: {from: string; entries: number}[] };
  detector: { status: string; data_through?: string; next_tile?: number; last_batch: Batch; batches: Batch[]; processed_tiles?: number; input_entry_capacity?: number };
}

export interface CampaignAlert extends Campaign { kind: "campaign"; key: string; decision: Case; sites: string[]; suppressed: number }
export interface DomainAlert extends Domain { kind: "domain"; key: string; decision: Case; source: Source; standalone: boolean; campaigns: CampaignAlert[]; suppressed: boolean }
export type Alert = CampaignAlert | DomainAlert;

export const outcomes: Record<Outcome, string> = { suspicious: "Suspicious activity", legitimate: "Legitimate activity", inconclusive: "Insufficient evidence" };
export const states: Record<Workflow, string> = { new: "New", investigating: "Investigating", resolved: "Resolved" };
export const formatNumber = (value?: number | null) => Number.isFinite(value) ? new Intl.NumberFormat("en-US").format(value!) : "Unavailable";
export const shortNumber = (value: number) => new Intl.NumberFormat("en-US", {notation: "compact", maximumFractionDigits: 1}).format(value);
export const brandKey = (value: string) => value.trim().toLowerCase();
export const domainKey = (brand: string, domain: string) => brandKey(brand) + "|" + domain.toLowerCase().replace(/\.$/, "");
export const nameOf = (alert: Alert) => alert.kind === "campaign" ? alert.brand + " lookalike campaign" : alert.domain;
export const lastSeen = (alert: Alert) => alert.last_seen ?? alert.first_seen ?? (alert.kind === "domain" ? alert.campaigns[0]?.last_seen : undefined);
export const labelForSource = {live: "Live CT feed", historical: "Historical run", saved: "Saved evidence"};
export const humanize = (value: string) => value.replaceAll("_", " ").replace(/^./, (letter) => letter.toUpperCase());

export function timeLabel(value?: string | number, includeDay = false) {
  const date = value === undefined ? null : new Date(value);
  if (!date || Number.isNaN(date.getTime())) return "Unavailable";
  return new Intl.DateTimeFormat("en-GB", {timeZone: "UTC",
    ...(includeDay ? {day: "numeric", month: "short"} : {}),
    hour: "2-digit", minute: "2-digit", hourCycle: "h23"}).format(date);
}

export function duration(seconds?: number) {
  if (!Number.isFinite(seconds) || seconds! < 0) return "Unavailable";
  const rounded = Math.round(seconds!);
  if (rounded < 60) return rounded + " s";
  return Math.floor(rounded / 60) + " min " + (rounded % 60) + " s";
}

export function hostname(value: string) {
  const text = value.trim();
  if (!text.includes(".") || /[\\\s]/.test(text)) return null;
  try {
    const url = new URL(/^[a-z][a-z0-9+.-]*:\/\//i.test(text) ? text : "https://" + text);
    const name = url.hostname.replace(/\.$/, "");
    return ["https:", "http:"].includes(url.protocol) && !url.username && !url.password && name.includes(".") ? name : null;
  } catch { return null; }
}

export function buildWorkspace(data: Dashboard, catalog?: Catalog, batch?: BatchFindings) {
  const allowed = new Set(data.analyst.allowlist.map((rule) => domainKey(rule.brand, rule.domain)));
  const reviewed = new Set(data.analyst.reviewed);
  const {cases} = data.analyst;
  const caseFor = (key: string): Case => cases[key] ?? {state: reviewed.has(key) ? "resolved" : "new", events: []};
  const allCampaigns = new Map(data.campaigns.map((row) => [row.campaign_id, row]));
  for (const saved of Object.values(cases)) {
    const row = saved.evidence;
    if (row?.campaign_id && !allCampaigns.has(row.campaign_id)) {
      allCampaigns.set(row.campaign_id, {...row, campaign_id: row.campaign_id, source: "saved", site_count: row.site_count ?? 0});
    }
  }

  const domains = new Map<string, DomainAlert>();
  function addDomain(domain: Domain, source: Source, standalone: boolean, campaign?: CampaignAlert) {
    const id = domainKey(domain.brand, domain.domain);
    const key = "domain:" + id;
    if (allowed.has(id) && source !== "saved") return;
    const known = domains.get(id);
    if (!known) {
      domains.set(id, {...domain, key, kind: "domain", decision: caseFor(key), source,
        standalone, campaigns: campaign ? [campaign] : [], suppressed: allowed.has(id)});
      return;
    }
    if (campaign) known.campaigns.push(campaign);
    if (source === "live") known.source = source;
    known.standalone ||= standalone;
    if (domain.first_seen && (!known.first_seen || known.first_seen > domain.first_seen)) known.first_seen = domain.first_seen;
    if (domain.last_seen && (!known.last_seen || known.last_seen < domain.last_seen)) known.last_seen = domain.last_seen;
    if (domain.match_method) known.match_method = domain.match_method;
    if (domain.batch_run) {
      known.batch_run = domain.batch_run;
      known.alias = domain.alias;
      known.matched_token = domain.matched_token;
      known.label_source = domain.label_source;
      known.context_signal = domain.context_signal;
    }
  }

  for (const row of data.domains) addDomain(row, "live", true);
  const campaigns: CampaignAlert[] = Array.from(allCampaigns.values(), (row) => {
    const names = [...new Set([...(row.matched_sites ?? []), ...(row.sample_sites ?? [])])];
    const sites = names.filter((site) => !allowed.has(domainKey(row.brand, site)));
    const key = "campaign:" + row.campaign_id;
    const alert: CampaignAlert = {...row, key, kind: "campaign", sites, suppressed: names.length - sites.length, decision: caseFor(key)};
    for (const domain of sites) addDomain({brand: row.brand, domain, pattern: row.pattern}, row.source, false, alert);
    return alert;
  });

  for (const row of catalog?.findings?.rows ?? []) {
    addDomain({brand: row.brand, domain: row.name, match_method: row.match_method, first_seen: row.first_seen_in_window}, "historical", true);
  }
  if (batch?.run) {
    for (const row of batch.rows) addDomain(batchDomain(row, batch.run), "historical", true);
  }
  for (const saved of Object.values(cases)) {
    const row = saved.evidence;
    if (row?.domain && !domains.has(domainKey(row.brand, row.domain))) addDomain({...row, domain: row.domain}, "saved", true);
  }
  const items: Alert[] = [...campaigns, ...domains.values()];
  return {
    campaigns, items, byKey: new Map(items.map((item) => [item.key, item])),
    visible: items.filter((alert) => alert.kind === "domain" ?
      (!alert.suppressed || alert.decision.state !== "new") && (alert.standalone || alert.decision.state !== "new") :
      alert.suppressed === 0 || alert.suppressed < alert.site_count || alert.decision.state !== "new"),
  };
}

export function assessment(alert: Alert) {
  if (alert.kind === "domain") {
    if (alert.campaigns.length) return {label: "Campaign evidence", tone: "neutral", priority: 2};
    const contextual = /(?:^|-)(?:login|auth|verify|secure|wallet|account|billing|payment|signin)(?:-|$)/.test(alert.pattern ?? "");
    return contextual ? {label: "Credential-themed name", tone: "warning", priority: 2} : {label: "Brand lookalike", tone: "neutral", priority: 1};
  }
  const verdict = alert.investigation?.verdict?.verdict ?? alert.review?.verdict ?? alert.assessment;
  if (verdict === "likely_coordinated") return {label: "Coordination suspected", tone: "danger", priority: 5};
  if (verdict === "needs_review") return {label: "Coordination unclear", tone: "warning", priority: 4};
  if (verdict === "weak_evidence") return {label: "Weak coordination signal", tone: "neutral", priority: 0};
  if (alert.in_review_window === false) return {label: "Outside automated review window", tone: "neutral", priority: 1};
  return alert.source === "live" || alert.selected_for_review ?
    {label: "Awaiting automated review", tone: "warning", priority: 3} : {label: "Shared naming pattern", tone: "neutral", priority: 1};
}

export function saveEvidence(alert: Alert): Evidence {
  const base = {brand: alert.brand, first_seen: alert.first_seen ?? undefined, last_seen: alert.last_seen ?? undefined,
    pattern: alert.pattern?.slice(0, 253), match_method: alert.match_method, observed_hours: alert.observed_hours};
  if (alert.kind === "domain") return {...base, domain: alert.domain, batch_run: alert.batch_run,
    alias: alert.alias, matched_token: alert.matched_token, label_source: alert.label_source, context_signal: alert.context_signal};
  const review = alert.investigation?.verdict ?? alert.review;
  return {...base, campaign_id: alert.campaign_id, site_count: alert.site_count, suffix_count: alert.suffix_count,
    sample_sites: alert.sites.slice(0, 20), assessment: review?.verdict ?? alert.assessment,
    assessment_reason: (review?.reason ?? alert.assessment_reason)?.slice(0, 1600)};
}
