import { ArrowUpRight, Layers3, Radio, Search, Workflow } from "lucide-react";
import { useState } from "react";
import { assessment, formatNumber, lastSeen, shortNumber, timeLabel, type Alert, type CampaignAlert,
  type Dashboard, type Telemetry, type Workflow as Status } from "./model";
import { AlertTable, DetailLink, Notice, PageHeading, PanelHeading } from "./ui";

const hour = 3_600_000;

function getHours(campaigns: CampaignAlert[], through?: string) {
  const timestamp = Date.parse(through ?? "");
  if (!Number.isFinite(timestamp)) return [];
  const start = Math.floor(timestamp / hour) * hour - 11 * hour;
  const periods = Array.from({length: 12}, (_, i) => ({start: start + i * hour, campaigns: [] as CampaignAlert[]}));
  for (const campaign of campaigns) {
    const position = Math.floor((Date.parse(campaign.first_seen ?? "") - start) / hour);
    periods[position]?.campaigns.push(campaign);
  }
  return periods;
}

function CampaignActivity({periods, through}: {periods: ReturnType<typeof getHours>; through?: string}) {
  const peak = Math.max(1, ...periods.map((period) => period.campaigns.length));
  const step = Math.max(1, Math.ceil(peak / 12));
  const steps = Math.max(6, Math.ceil(peak / step));
  const total = periods.reduce((sum, period) => sum + period.campaigns.length, 0);
  const [focus, setFocus] = useState<number>();
  const chosen = periods.find((period) => period.start === focus);
  return <figure className="signal-panel" aria-labelledby="signal-caption">
    <div className="signal-art" aria-hidden="true"/>
    <figcaption id="signal-caption"><Radio size={17} aria-hidden="true"/> Campaign activity <span>12 hours (UTC)</span></figcaption>
    <div className="signal-value">
      <strong>{periods.length ? formatNumber(chosen ? chosen.campaigns.length : total) : "Unavailable"}</strong>
      <div><span>{chosen ? "campaigns in this hour" : "published campaigns"}</span>
        <small>{chosen ? timeLabel(chosen.start) + " to " + timeLabel(chosen.start + hour) : through ? "Through " + timeLabel(through, true) + " UTC" : "Awaiting a detector snapshot"}</small></div>
    </div>
    {periods.length ? <div className="signal-meter" role="group" aria-label="Campaign count by hour">
      {periods.map(({start, campaigns}, index) => <div key={start} className="signal-column"
        onPointerEnter={() => setFocus(start)} onPointerLeave={() => setFocus(undefined)}>
        <span className="signal-pixels" aria-hidden="true">{Array.from({length: steps}, (_, row) =>
          <i className={row < Math.ceil(campaigns.length / step) ? "lit" : ""} key={row}/>)}</span>
        <button className="signal-time" type="button" onFocus={() => setFocus(start)} onBlur={() => setFocus(undefined)}
          onClick={() => setFocus(start)} aria-label={timeLabel(start, true) + " UTC: " + campaigns.length + " campaigns"}>
          {index % 2 === 0 ? timeLabel(start) : <span aria-hidden="true">·</span>}
        </button>
      </div>)}
    </div> : <p className="signal-empty">No live campaign window has been published.</p>}
  </figure>;
}

function BrandActivity({periods, selected, select}: {
  periods: ReturnType<typeof getHours>; selected?: string; select: (value: string) => void;
}) {
  const paired = periods.filter((_, index) => index % 2 === 0).map((period, index) => ({
    start: period.start, campaigns: [...period.campaigns, ...(periods[index * 2 + 1]?.campaigns ?? [])],
  }));
  const activity = new Map<string, number>();
  for (const {campaigns} of periods) for (const campaign of campaigns) activity.set(campaign.brand, (activity.get(campaign.brand) ?? 0) + 1);
  const brands = [...activity].sort(([a, x], [b, y]) => y - x || a.localeCompare(b)).slice(0, 5);
  const peak = Math.max(1, ...paired.flatMap((period) => brands.map(([brand]) => period.campaigns.filter((row) => row.brand === brand).length)));
  return <section className="panel brand-activity">
    <PanelHeading title="Brand activity"><span className="subtle-label">UTC</span></PanelHeading>
    <p className="panel-description">Select a two-hour window to inspect its campaigns.</p>
    {brands.length ? <table className="heatmap">
      <thead><tr><th scope="col">Brand</th>{paired.map(({start}) => <th key={start} scope="col">{timeLabel(start)}</th>)}</tr></thead>
      <tbody>{brands.map(([brand]) => <tr key={brand}>
        <th scope="row" title={brand}>{brand}</th>
        {paired.map(({start, campaigns}) => {
          const count = campaigns.filter((row) => row.brand === brand).length;
          const key = JSON.stringify([brand, start]);
          return <td key={start}>{count ? <button type="button" className="heat-cell"
            data-density={Math.ceil(count / peak * 4)} aria-pressed={selected === key}
            aria-label={brand + ", " + timeLabel(start) + " UTC: " + count + (count === 1 ? " campaign" : " campaigns")}
            onClick={() => select(key)}>{count}</button> : <span className="heat-cell empty-cell">0</span>}</td>;
        })}
      </tr>)}</tbody>
    </table> : <Notice>No campaigns are available in this window.</Notice>}
    {brands.length > 0 && <div className="matrix-key"><span>Fewer campaigns</span>{[1, 2, 3, 4].map((level) => <i className="heat-cell" key={level} data-density={level}/>)}<span>More</span></div>}
  </section>;
}

export function IngestionChart({telemetry, compact = false}: {telemetry?: Telemetry; compact?: boolean}) {
  const values = telemetry?.ingest.intervals ?? [];
  const peak = Math.max(1, ...values.map((point) => point.entries));
  return values.length ? <div className={"intake-chart" + (compact ? " intake-compact" : "")} role="group" aria-label="Certificate uploads in five-minute intervals">
    {values.map(({from, entries}) => <div className="intake-column" key={from} tabIndex={0} aria-label={timeLabel(from) + " UTC: " + formatNumber(entries) + " entries"}>
      <strong>{shortNumber(entries)}</strong><span className="intake-track"><i style={{height: (entries / peak * 100) + "%"}}/></span>
      <small>{timeLabel(from)}</small>
    </div>)}
  </div> : <p className="chart-empty">{telemetry ? "Upload measurements unavailable." : "Loading upload measurements…"}</p>;
}

export function Overview({dashboard, campaigns, alerts, telemetry}: {
  dashboard: Dashboard; campaigns: CampaignAlert[]; alerts: Alert[]; telemetry?: Telemetry;
}) {
  const [selected, setSelected] = useState<string>();
  const current = campaigns.filter((row) => row.source === "live");
  const periods = getHours(current, dashboard.live.data_through);
  const activeAlerts = alerts.filter((row) => row.source === "live").sort((a, b) => (lastSeen(b) ?? "").localeCompare(lastSeen(a) ?? ""));
  const selection = selected ? JSON.parse(selected) as [string, number] : null;
  const selectedRows = selection ? periods.filter(({start}) => start >= selection[1] && start < selection[1] + 2 * hour)
    .flatMap(({campaigns}) => campaigns.filter((alert) => alert.brand === selection[0])) : activeAlerts;
  const statuses: {key: Status; title: string}[] = [
    {key: "new", title: "New alerts"}, {key: "investigating", title: "Investigating"}, {key: "resolved", title: "Resolved"},
  ];
  return <div className="operations-page">
    <PageHeading title="Detection workspace" description="Investigate brand lookalikes found in certificate logs."
      actions={<form className="quick-lookup" action="/" method="get">
        <input type="hidden" name="view" value="search"/>
        <label className="visually-hidden" htmlFor="overview-query">Domain or brand</label>
        <Search size={17} aria-hidden="true"/>
        <input id="overview-query" type="search" name="q" placeholder="Find a domain or brand" required/>
        <button type="submit" aria-label="Search detections"><ArrowUpRight size={17}/></button>
      </form>}/>
    <div className="operations-top">
      <CampaignActivity periods={periods} through={dashboard.live.data_through}/>
      <section className="panel triage-panel">
        <PanelHeading title="Triage queue"><DetailLink href="/?view=inbox">Inbox</DetailLink></PanelHeading>
        <div className="triage-rows">
          <a href="/?view=inbox&status=all&type=campaign&source=live&sort=recent">
            <span>{dashboard.live.campaign_count == null ? "Published live campaigns" : "Total retained live campaigns"}</span>
            <strong>{formatNumber(dashboard.live.campaign_count ?? current.length)}</strong>
          </a>
          {statuses.map(({key, title}) => <a key={key} href={"/?view=inbox&status=" + key}>
            <span>{title}</span><strong>{formatNumber(alerts.filter((row) => row.decision.state === key && (key !== "new" || row.source === "live")).length)}</strong>
          </a>)}
          <a href="/?view=inbox&status=new&signal=coordinated"><span>Suspected coordination</span>
            <strong>{formatNumber(current.filter((row) => row.decision.state === "new" && assessment(row).tone === "danger").length)}</strong>
          </a>
        </div>
      </section>
      <BrandActivity periods={periods} selected={selected} select={(next) => setSelected(next === selected ? undefined : next)}/>
    </div>
    <div className="overview-grid operations-bottom">
      <section className="panel recent-panel">
        <PanelHeading title={selection ? selection[0] + " campaigns" : "Recent detections"}>{selection ?
          <button className="button quiet" onClick={() => setSelected(undefined)}>Clear selection</button> : <DetailLink href="/?view=inbox">All alerts</DetailLink>}</PanelHeading>
        {selection && <p className="panel-description">{timeLabel(selection[1], true)} to {timeLabel(selection[1] + 2 * hour)} UTC</p>}
        {selectedRows.length ? <AlertTable items={selection ? selectedRows : selectedRows.slice(0, 4)} compact from="overview"/> :
          <Notice>No published detections match this view.</Notice>}
      </section>
      <section className="panel certificate-panel">
        <PanelHeading title="Certificate intake"><DetailLink href="/?view=pipeline">Pipeline</DetailLink></PanelHeading>
        <div className="intake-figure"><Layers3 size={16} aria-hidden="true"/><strong>{formatNumber(telemetry?.ingest.entries_15m)}</strong></div>
        <p className="panel-description">Entries uploaded in the last 15 minutes</p>
        <IngestionChart telemetry={telemetry} compact/>
        <div className="panel-foot"><Workflow size={15} aria-hidden="true"/>{telemetry?.ingest.status === "available" ? "Measured in Cloud Storage" :
          telemetry?.ingest.sampled_at ? "Last available Cloud Storage sample" : "Awaiting upload metrics"}</div>
      </section>
    </div>
  </div>;
}
