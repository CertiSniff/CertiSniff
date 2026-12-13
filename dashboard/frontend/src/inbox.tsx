import { ArrowRight, ListFilter, Search } from "lucide-react";
import { useEffect, useState, type FormEvent } from "react";
import { useResource } from "./api";
import { assessment, batchDomain, brandKey, domainKey, formatNumber, hostname, lastSeen, states,
  type Alert, type BatchFindings, type Brand, type Dashboard, type DomainAlert, type Workflow } from "./model";
import { AlertTable, DetailLink, Notice, PageHeading, PanelHeading } from "./ui";

function BatchResults({path, dashboard, back, page, setPage}: {
  path: string; dashboard: Dashboard; back: string; page: number; setPage: (page: number) => void;
}) {
  const batch = useResource<BatchFindings>(path);
  const run = batch.data?.run;
  const rows = run ? (batch.data?.rows ?? []).map((row): DomainAlert => {
    const key = "domain:" + domainKey(row.brand, row.name);
    return {...batchDomain(row, run), key, kind: "domain", source: "historical", standalone: true,
      campaigns: [], suppressed: false, decision: dashboard.analyst.cases[key] ?? {state: "new", events: []}};
  }) : [];
  const total = batch.data?.total ?? 0;
  const current = batch.data?.page ?? page;
  return <section id="batch-findings" className="panel inbox-panel">
    <PanelHeading title="Domain detector matches"><span className="subtle-label">Spark batch</span></PanelHeading>
    {run && <p className="panel-description">Run {run} · {formatNumber(total)} matches</p>}
    {batch.loading ? <Notice>Searching the domain detector’s batch results…</Notice> :
      batch.error ? <Notice error>{batch.error}</Notice> :
      !run ? <Notice>The domain detector’s batch search index is unavailable on this server.</Notice> :
      rows.length ? <AlertTable items={rows} from="search" back={back}/> :
      <Notice>No matches in this domain detector run.</Notice>}
    {total > 15 && <div className="pagination">
      <span>Page {current + 1} of {Math.ceil(total / 15)}</span>
      <div><button className="button" disabled={!current} onClick={() => setPage(current - 1)}>Previous batch page</button>
        <button className="button" disabled={(current + 1) * 15 >= total} onClick={() => setPage(current + 1)}>Next batch page</button></div>
    </div>}
  </section>;
}

export function Inbox({alerts, dashboard, brands, search, route}: {
  alerts: Alert[]; dashboard: Dashboard; brands: Brand[]; search: boolean; route: URLSearchParams;
}) {
  const term = route.get("q") ?? route.get("domain") ?? route.get("brand") ?? "";
  const [input, setInput] = useState(term);
  const [query, setQuery] = useState(term);
  const [kind, setKind] = useState(route.get("type") ?? "all");
  const status = route.get("status");
  const [state, setState] = useState<Workflow | "all">(
    status === "all" || status === "resolved" || status === "investigating" ? status : "new");
  const [source, setSource] = useState(route.get("source") ?? (search || state !== "new" ? "all" : "live"));
  const [sort, setSort] = useState(route.get("sort") ?? (search ? "recent" : "priority"));
  const [page, setPage] = useState(Math.max(0, Number.parseInt(route.get("page") ?? "", 10) - 1 || 0));
  const [batchPage, setBatchPage] = useState(Math.max(0, Number.parseInt(route.get("batchPage") ?? "", 10) - 1 || 0));
  const [coordinated, setCoordinated] = useState(route.get("signal") === "coordinated");
  const limit = 15;
  const domain = hostname(query);
  const known = domain ? brands.filter((brand) => brand.official_domains.split(";").some((name) => {
    const base = name.trim().toLowerCase();
    return base && (domain === base || domain.endsWith("." + base));
  })).map((row) => brandKey(row.brand)) : [];
  const typed = query.toLowerCase();
  const aliasBrands = domain || !typed ? [] : brands.filter((brand) => brandKey(brand.brand) === typed ||
    brand.aliases.split(";").some((alias) => alias.trim().toLowerCase() === typed)).map((row) => brandKey(row.brand));
  const batchParams = new URLSearchParams({page: String(batchPage)});
  if (domain && !known.length) batchParams.set("hostname", domain);
  if (known.length) known.forEach((brand) => batchParams.append("brand", brand));
  if (!domain && typed) {
    for (const brand of aliasBrands.length ? aliasBrands : [query]) batchParams.append("brand", brand);
  }
  const showBatch = search && Boolean(query) && kind !== "campaign" && source !== "live";
  const results = alerts.filter((row) => {
    if (source !== "all" && source !== row.source && !(source === "historical" && row.source === "saved")) return false;
    if (kind !== "all" && kind !== row.kind) return false;
    if (coordinated && assessment(row).tone !== "danger") return false;
    if (!search) return state === "all" || row.decision.state === state;
    if (row.kind === "domain" && row.suppressed) return false;
    if (!typed) return false;
    if (known.includes(brandKey(row.brand)) || aliasBrands.includes(brandKey(row.brand)) || brandKey(row.brand) === typed) return true;
    if (domain) return row.kind === "campaign" ? row.sites.includes(domain) : row.domain === domain;
    return [row.brand, row.pattern ?? "", row.kind === "domain" ? row.domain : ""].some((value) => value.toLowerCase().includes(typed));
  }).sort((a, b) => {
    const exact = (row: Alert) => row.kind === "domain" && row.domain === domain ? 1 : 0;
    return exact(b) - exact(a) || (sort === "priority" ? assessment(b).priority - assessment(a).priority : 0)
      || (lastSeen(b) ?? "").localeCompare(lastSeen(a) ?? "") || a.key.localeCompare(b.key);
  });
  const pageCount = Math.max(1, Math.ceil(results.length / limit));
  const actualPage = Math.min(page, pageCount - 1);
  const start = actualPage * limit;
  const view = search ? "search" : "inbox";
  const context = new URLSearchParams({view, type: kind, source, sort});
  if (search && query) context.set("q", query);
  if (!search) context.set("status", state);
  if (coordinated) context.set("signal", "coordinated");
  if (actualPage) context.set("page", String(actualPage + 1));
  if (showBatch && batchPage) context.set("batchPage", String(batchPage + 1));
  const returnHref = "/?" + context;
  useEffect(() => {
    history.replaceState(null, "", returnHref);
  }, [returnHref]);

  function submit(event: FormEvent) {
    event.preventDefault();
    const next = input.trim();
    setQuery(next);
    setPage(0);
    setBatchPage(0);
  }

  return <div className="review-workspace">
    <PageHeading title={search ? "Domain search" : "Alert inbox"} description={search ?
      "Search domain detector matches, live observations, and campaigns by hostname, URL, or monitored brand." :
      "Review new signals and resume active investigations."}/>
    {search ? <section className="search-console">
      <form className="search-panel" onSubmit={submit}>
        <label htmlFor="domain-search">Domain or brand</label>
        <div className="search-field-row">
          <div className="search-input"><Search size={19} aria-hidden="true"/><input type="search" id="domain-search" value={input}
            placeholder="example.com or a brand name" onChange={(event) => setInput(event.target.value)}/></div>
          <button className="button primary" type="submit">Search detections <ArrowRight size={16} aria-hidden="true"/></button>
        </div>
      </form>
      <DetailLink href="/?view=watchlist">Browse monitored brands</DetailLink>
      {showBatch && <a className="detail-link batch-jump" href="#batch-findings">Jump to domain detector matches</a>}
    </section> : <div className="status-tabs queue-states" aria-label="Alert status">
      <button type="button" aria-pressed={state === "all"} onClick={() => {setState("all"); setPage(0);}}>All statuses</button>
      {(Object.entries(states) as [Workflow, string][]).map(([key, label]) =>
        <button key={key} type="button" aria-pressed={state === key} onClick={() => {setState(key); setSource(key === "new" ? "live" : "all"); setPage(0);}}>
          {label}<span>{formatNumber(alerts.filter((row) => row.decision.state === key && (key !== "new" || row.source === "live")).length)}</span>
        </button>)}
    </div>}
    <div className={showBatch ? "combined-results" : undefined}>
    {(!search || query) && <section className="panel inbox-panel review-results">
      <PanelHeading title={search ? "Campaigns and published observations" : state === "all" ?
        (kind === "campaign" ? "All campaigns" : "All alerts") : state === "new" ? "New alerts" : states[state]}>
        <span role="status" className="subtle-label">{formatNumber(results.length)} {results.length === 1 ? "result" : "results"}</span>
      </PanelHeading>
      {!search && kind === "campaign" && source === "live" && dashboard.live.campaign_count != null &&
        <p className="panel-description">{formatNumber(dashboard.live.campaign_count)} live campaigns retained
          {dashboard.live.retain_hours ? ` over up to ${dashboard.live.retain_hours} hours` : ""}.
          The automated review window covers {formatNumber(dashboard.live.review_window_count ?? 0)} recent campaigns.</p>}
      <div className="filters">
        <label>Alert type<select value={kind} onChange={(event) => {setKind(event.target.value); setPage(0);}}>
          <option value="all">All types</option><option value="campaign">Campaigns</option><option value="domain">Individual domains</option>
        </select></label>
        <label>Source<select value={source} onChange={(event) => {setSource(event.target.value); setPage(0);}}>
          <option value="all">All sources</option><option value="live">Live CT feed</option><option value="historical">Historical and saved</option>
        </select></label>
        <label>Sort<select value={sort} onChange={(event) => {setSort(event.target.value); setPage(0);}}>
          <option value="priority">Review priority</option><option value="recent">Latest activity</option>
        </select></label>
      </div>
      {coordinated && <Notice action={<button type="button" className="button quiet" onClick={() => {
        setCoordinated(false);
        setPage(0);
      }}>Clear filter</button>}>Coordination suspected</Notice>}
      {search && domain && dashboard.analyst.allowlist.some((rule) => rule.domain === domain) &&
        <Notice>Allowlisted matches for this hostname are hidden.</Notice>}
      {search && known.length > 0 && <Notice>Listed official hostname. Results show associated brand detections.</Notice>}
      {kind === "domain" && source !== "historical" && !dashboard.domain_feed.published &&
        <Notice>The current worker publishes campaigns. Related domains remain searchable in campaign evidence.</Notice>}
      {results.length ? <AlertTable items={results.slice(start, start + limit)} from={view} back={returnHref}/> :
        <div className="results-empty"><ListFilter size={22} aria-hidden="true"/>
          <p>{search ? "No published evidence matches this search and filters." : "No alerts match these filters."}</p>
        </div>}
      {results.length > limit && <div className="pagination">
        <span>{formatNumber(start + 1)}–{formatNumber(Math.min(start + limit, results.length))} of {formatNumber(results.length)}
          {" · Page "}{actualPage + 1} of {pageCount}</span>
        <div><button className="button" disabled={!actualPage} onClick={() => setPage(0)}>First</button>
          <button className="button" disabled={!actualPage} onClick={() => setPage(actualPage - 1)}>Previous</button>
          <button className="button" disabled={actualPage + 1 >= pageCount} onClick={() => setPage(actualPage + 1)}>Next</button>
          <button className="button" disabled={actualPage + 1 >= pageCount} onClick={() => setPage(pageCount - 1)}>Last</button></div>
      </div>}
    </section>}
    {showBatch && <BatchResults key={batchParams.toString()} path={"/api/domain-findings?" + batchParams}
      dashboard={dashboard} back={returnHref} page={batchPage} setPage={setBatchPage}/>}
    </div>
  </div>;
}
