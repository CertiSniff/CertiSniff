import { ArrowLeft, Fingerprint, ListFilter, ShieldCheck } from "lucide-react";
import { useState, type FormEvent } from "react";
import { post } from "./api";
import { assessment, domainKey, duration, formatNumber, humanize, labelForSource, nameOf, outcomes, saveEvidence, states,
  timeLabel, type Alert, type Analyst, type CampaignAlert, type Outcome, type Workflow } from "./model";
import { alertHref, Badge, DetailLink, Modal, Notice, PageHeading, PanelHeading } from "./ui";

export function RuleForm({brand = "", domain = "", onSaved}: {brand?: string; domain?: string; onSaved: (value: Analyst) => void}) {
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const fields = new FormData(event.currentTarget);
    setBusy(true);
    try {
      onSaved(await post<Analyst>("/api/allowlist", {...Object.fromEntries(fields), action: "add"}));
    } catch (problem) {
      setError(problem instanceof Error ? problem.message : "Could not save rule.");
    } finally {setBusy(false);}
  }
  return <form className="form" onSubmit={submit}>
    <label>Brand<input name="brand" defaultValue={brand} required maxLength={120}/></label>
    <label>Exact hostname<input name="domain" defaultValue={domain} required maxLength={253}/></label>
    <label>Verification note<textarea name="reason" required maxLength={300}/></label>
    {error && <Notice error>{error}</Notice>}
    <button className="button primary" disabled={busy}>{busy ? "Saving…" : "Save allowlist rule"}</button>
  </form>;
}

function DomainList({alert, returnHref}: {alert: CampaignAlert; returnHref: string}) {
  const [query, setQuery] = useState("");
  const matching = alert.sites.filter((name) => name.toLowerCase().includes(query.trim().toLowerCase()));
  return <section className="panel evidence-panel">
    <PanelHeading title="Matched domains"><span className="subtle-label">{formatNumber(alert.sites.length)} published</span></PanelHeading>
    {alert.sites.length ? <>
      <label className="inline-search"><ListFilter size={16} aria-hidden="true"/><span className="visually-hidden">Filter matched domains</span>
        <input type="search" placeholder="Filter matched domains" value={query} onChange={(event) => setQuery(event.target.value)}/></label>
      <ul className="domain-list">{matching.map((name) => <li key={name}><a href={"/?" + new URLSearchParams({
        view: "alert", alert: "domain:" + domainKey(alert.brand, name), back: returnHref,
      })}>{name}</a></li>)}</ul>
      {matching.length === 0 && <Notice>No published domains match the filter.</Notice>}
    </> : <Notice>No matching hostnames were published for this observation.</Notice>}
    {alert.suppressed > 0 && <p className="panel-description">{formatNumber(alert.suppressed)} allowlisted domains hidden. Detector totals still include them.</p>}
    {alert.matched_sites_through && <p className="panel-description">Domain export through {timeLabel(alert.matched_sites_through, true)} UTC.</p>}
  </section>;
}

function ReviewEvidence({alert}: {alert: CampaignAlert}) {
  const review = alert.investigation?.verdict ?? alert.review;
  return <section className="panel evidence-panel">
    <PanelHeading title="Automated assessment"><Badge alert={alert}/></PanelHeading>
    <p className="panel-description">{review?.reason ?? alert.assessment_reason ??
      (alert.source === "live" ? "No automated assessment has been published yet." : "The historical shortlist supplied this detection.")}</p>
    {review?.uncertainty && <p className="panel-description">{review.uncertainty}</p>}
    {alert.investigation?.provider_status && <p className="panel-description">{alert.investigation.provider_status}</p>}
    {(alert.investigation?.steps ?? []).map((step, index) => <details className="evidence-step" key={index}>
      <summary>{humanize(step.request?.job ?? step.result?.job ?? "Supporting query")}</summary>
      {step.request?.reason && <p>{step.request.reason}</p>}
      {step.result && <p>{formatNumber(step.result.group_count ?? 0)} result groups. {formatNumber(step.result.covered_dates?.length ?? 0)} fully covered days,
        {" "}{formatNumber(step.result.partially_covered_dates?.length ?? 0)} partial and {formatNumber(step.result.missing_dates?.length ?? 0)} missing.</p>}
      {step.result?.rows?.filter((row) => row.brand && row.same_utc_hour_sites).slice(0, 10).map((row, i) =>
        <div key={i} className="query-row"><strong>{row.brand}</strong><span>{formatNumber(row.same_utc_hour_sites)} sites in the same UTC hour</span></div>)}
      {step.error && <p>{step.error}</p>}
    </details>)}
  </section>;
}

export function AlertDetail({alert, route, onAnalyst}: {alert: Alert; route: URLSearchParams; onAnalyst: (value: Analyst) => void}) {
  const [dialog, setDialog] = useState<"resolve" | "allowlist">();
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const from = route.get("from");
  const back = route.get("back");
  const safeBack = back?.startsWith("/?") ? back : undefined;
  const backView = safeBack ? new URLSearchParams(safeBack.slice(2)).get("view") : undefined;
  const returnTo = safeBack ??
    (from === "search" ? "/?view=search" : from === "overview" ? "/" : "/?view=inbox");
  const registry = alert.kind === "campaign";
  const start = Date.parse(alert.first_seen ?? "");
  const end = Date.parse(alert.last_seen ?? "");
  const signal = assessment(alert);
  async function update(state: Workflow, outcome?: Outcome, note = "") {
    setBusy(true);
    setError("");
    try {
      onAnalyst(await post<Analyst>("/api/cases", {item: alert.key, state, outcome, note, evidence: saveEvidence(alert)}));
      setDialog(undefined);
    } catch (problem) {
      setError(problem instanceof Error ? problem.message : "Could not save decision.");
    } finally {setBusy(false);}
  }

  return <>
    <a className="back-link" href={returnTo}><ArrowLeft size={15} aria-hidden="true"/> {backView === "alert" ? "Back to campaign" :
      from === "overview" ? "Back to overview" : from === "search" ? "Back to search" : "Back to inbox"}</a>
    <PageHeading title={nameOf(alert)} description={labelForSource[alert.source]}
      actions={<Badge alert={alert}/>}/>
    <div className="case-layout">
      <div className="case-main">
        <section className="panel evidence-panel">
          <PanelHeading title="Why it was flagged"><Fingerprint size={17} aria-hidden="true"/></PanelHeading>
          <p className="panel-description">{registry ?
            alert.pattern === "{brand}" ? "Several sites use the exact brand name across public suffixes. Legitimate regional sites can share this pattern." :
              "Several sites matched this brand with the same naming pattern in an hourly window." :
            alert.match_method ? "The domain detector recorded a " + humanize(alert.match_method).toLowerCase() + " match." :
              "This hostname resembles the monitored brand in certificate records."}</p>
          {alert.pattern && <code className="pattern">{alert.pattern}</code>}
          <dl className="evidence-facts">
            <div><dt>First seen (UTC)</dt><dd>{timeLabel(alert.first_seen, true)}</dd></div>
            <div><dt>Last seen (UTC)</dt><dd>{timeLabel(alert.last_seen, true)}</dd></div>
            {registry && <div><dt>Observed sites</dt><dd>{formatNumber(alert.site_count)}</dd></div>}
            {registry && <div><dt>Window</dt><dd>{duration((end - start) / 1000)}</dd></div>}
          </dl>
        </section>
        {registry ? <>
          <DomainList alert={alert} returnHref={alertHref(alert, from ?? undefined, safeBack)}/>
          <ReviewEvidence alert={alert}/>
        </> : <>
        {alert.batch_run && <section className="panel evidence-panel">
          <PanelHeading title="Domain detector evidence"><span className="subtle-label">Spark batch</span></PanelHeading>
          <dl className="evidence-facts">
            <div><dt>Run</dt><dd>{alert.batch_run}</dd></div>
            {alert.alias && <div><dt>Brand alias</dt><dd><code>{alert.alias}</code></dd></div>}
            {alert.matched_token && <div><dt>Matched token</dt><dd><code>{alert.matched_token}</code></dd></div>}
            {alert.match_method && <div><dt>Matching rule</dt><dd>{humanize(alert.match_method)}</dd></div>}
            {alert.label_source && <div><dt>Label source</dt><dd>{humanize(alert.label_source)}</dd></div>}
            {alert.context_signal !== undefined && <div><dt>Context signal</dt><dd>{alert.context_signal ? "Present" : "Absent"}</dd></div>}
          </dl>
        </section>}
        <section className="panel evidence-panel">
          <PanelHeading title="Campaign context"/>
          {alert.campaigns.length ? <ul className="domain-list">{alert.campaigns.map((row) =>
            <li key={row.key}><a href={alertHref(row, from ?? undefined)}>{nameOf(row)} ({timeLabel(row.first_seen, true)} UTC)</a></li>)}</ul> :
            <Notice>No published campaign currently contains this hostname.</Notice>}
          <p className="panel-description">{signal.label}</p>
        </section></>}
      </div>
      <aside className="case-side" aria-label="Analyst decision and history">
        <section className="panel evidence-panel decision-panel">
          <PanelHeading title="Analyst decision"><span className="badge" data-tone="neutral">{states[alert.decision.state]}</span></PanelHeading>
          {alert.decision.outcome && <p><strong>{outcomes[alert.decision.outcome]}</strong></p>}
          <div className="decision-buttons">
            {alert.decision.state === "new" && <button className="button primary" disabled={busy} onClick={() => update("investigating")}>Start investigation</button>}
            {alert.decision.state === "resolved" ? <button className="button" disabled={busy} onClick={() => update("investigating")}>Reopen investigation</button> :
              <button className={alert.decision.state === "investigating" ? "button primary" : "button"} disabled={busy} onClick={() => {setError(""); setDialog("resolve");}}>Resolve alert</button>}
            {alert.kind === "domain" && !alert.suppressed && <button className="button" onClick={() => setDialog("allowlist")}><ShieldCheck size={15}/> Allowlist hostname</button>}
          </div>
          {alert.kind === "domain" && alert.suppressed && <p className="panel-description">This hostname is allowlisted for {alert.brand}.</p>}
          {!dialog && error && <Notice error>{error}</Notice>}
        </section>
        <section className="panel evidence-panel">
          <PanelHeading title="Decision history"/>
          {alert.decision.events.length ? <ol className="decision-history">{alert.decision.events.map((event, i) => <li key={event.at + i}>
            <strong>{event.outcome ? outcomes[event.outcome] : states[event.state]}</strong><time dateTime={event.at}>{timeLabel(event.at, true)} UTC</time>
            {event.note && <p>{event.note}</p>}</li>)}</ol> : <p className="panel-description">No decision notes recorded.</p>}
        </section>
        <DetailLink href={"/?view=watchlist&brand=" + encodeURIComponent(alert.brand)}>View monitored brand</DetailLink>
      </aside>
    </div>
    {dialog === "resolve" && <Modal title="Resolve alert" close={() => setDialog(undefined)}>
      <form className="form" onSubmit={(event) => {
        event.preventDefault();
        const fields = new FormData(event.currentTarget);
        void update("resolved", fields.get("outcome") as Outcome, String(fields.get("note") ?? ""));
      }}>
        <label>Outcome<select name="outcome" required defaultValue=""><option value="" disabled>Choose an outcome</option>
          {Object.entries(outcomes).map(([key, label]) => <option key={key} value={key}>{label}</option>)}</select></label>
        <label>Analyst note<textarea name="note" required maxLength={1200}/></label>
        {error && <Notice error>{error}</Notice>}
        <button className="button primary" disabled={busy}>{busy ? "Saving…" : "Save resolution"}</button>
      </form>
    </Modal>}
    {dialog === "allowlist" && alert.kind === "domain" && <Modal title="Allowlist hostname" close={() => setDialog(undefined)}>
      <RuleForm brand={alert.brand} domain={alert.domain} onSaved={(value) => {setDialog(undefined); onAnalyst(value);}}/>
    </Modal>}
  </>;
}
