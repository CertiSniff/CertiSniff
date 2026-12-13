import { Activity, Database, Layers3, RefreshCw } from "lucide-react";
import { IngestionChart } from "./overview";
import { duration, formatNumber, timeLabel, type Catalog, type Dashboard, type Telemetry } from "./model";
import { Notice, PageHeading, PanelHeading } from "./ui";

const batchTime = new Intl.DateTimeFormat("en-GB", {timeZone: "UTC",
  day: "numeric", month: "short", hour: "2-digit", minute: "2-digit", second: "2-digit", hourCycle: "h23"});

function completedAt(value?: string) {
  const stamp = Date.parse(value ?? "");
  return Number.isFinite(stamp) ? batchTime.format(stamp) : "Unavailable";
}

export function Pipeline({telemetry, error, refresh}: {telemetry?: Telemetry; error: string; refresh: () => void}) {
  const ingest = telemetry?.ingest;
  const detector = telemetry?.detector;
  const batch = detector?.last_batch;
  const metrics = [
    {name: "Ingest", icon: Layers3, metric: "Tiles uploaded in 15 min", value: ingest?.tiles_15m, rows: [
      ["Compressed data in 15 min", ingest?.compressed_bytes_15m === undefined ? "Unavailable" : (ingest.compressed_bytes_15m / 1e6).toFixed(1) + " MB"],
      ["Last upload (UTC)", timeLabel(ingest?.last_uploaded_at, true)],
    ]},
    {name: "Parse and clean", icon: Activity, metric: "Cleaned site rows in last batch", value: batch?.cleaned_sites, rows: [
      ["Tiles in last batch", formatNumber(batch?.tiles)],
      ["Certificate rows parsed", formatNumber(batch?.parsed_rows)],
    ]},
    {name: "Write observations", icon: Database, metric: "New matched rows in last batch", value: batch?.inserted_rows, rows: [
      ["Existing rows updated", formatNumber(batch?.updated_rows)],
      ["Tiles committed", formatNumber(detector?.processed_tiles)],
    ]},
  ];
  return <div className="pipeline-workspace">
    <PageHeading title="Live pipeline" description="Certificate intake and row counts from completed Spark batches."
      actions={<button className="button" onClick={refresh}><RefreshCw size={15} aria-hidden="true"/> Refresh metrics</button>}/>
    {error && <Notice error>{error}</Notice>}
    <section className="panel pipeline-intake pipeline-chart-grid">
      <div className="intake-summary">
        <h2>Incoming certificate logs</h2>
        <strong className="pipeline-number">{ingest?.entries_15m === undefined ? "—" : formatNumber(ingest.entries_15m)}</strong>
        <p>Entries uploaded in the last 15 minutes</p>
        <small>{ingest?.sampled_at ? (ingest.status === "unavailable" ? "Last available sample " : "Storage checked ") +
          timeLabel(ingest.sampled_at, true) + " UTC" : "Cloud Storage"}</small>
      </div>
      <div className="intake-series">
        <PanelHeading title="Upload volume"><span className="subtle-label">5-minute intervals · UTC</span></PanelHeading>
        <IngestionChart telemetry={telemetry}/>
      </div>
    </section>
    <section className="panel stage-ledger" aria-label="Pipeline stages">
      {metrics.map(({name, icon: Icon, metric, value, rows}) => <article key={name}>
        <h2><Icon size={17} aria-hidden="true"/> {name}</h2>
        <p className="stage-metric"><strong>{value === undefined ? "Unavailable" : formatNumber(value)}</strong><span>{metric}</span></p>
        <dl>{rows.map(([label, value]) => <div key={label}><dt>{label}</dt><dd>{value}</dd></div>)}</dl>
      </article>)}
    </section>
    <section className="panel inbox-panel">
      <PanelHeading title="Cleaning activity">{batch?.finished_at &&
        <span className="subtle-label">Latest batch · {completedAt(batch.finished_at)} UTC</span>}</PanelHeading>
      {detector?.status === "unavailable" && detector.batches.length > 0 &&
        <Notice>The worker feed is temporarily unavailable. Showing its last published batches.</Notice>}
      {detector?.batches.length ? <div className="scroll-table"><table><thead><tr><th scope="col">Completed (UTC)</th><th scope="col">Tiles</th><th scope="col">Parsed</th>
        <th scope="col">Cleaned</th><th scope="col">New observations</th><th scope="col">Duration</th></tr></thead><tbody>
        {detector.batches.slice(0, 12).map((row, index) => <tr key={row.finished_at ?? index}>
          <td>{completedAt(row.finished_at)}</td><td>{formatNumber(row.tiles)}</td><td>{formatNumber(row.parsed_rows)}</td>
          <td>{formatNumber(row.cleaned_sites)}</td><td>{formatNumber(row.inserted_rows)}</td><td>{duration(row.seconds)}</td>
        </tr>)}</tbody></table></div> : <Notice>{detector?.status === "available" ?
          "This worker snapshot includes tile counts. Parsed, cleaned, and written row counts appear once the worker publishes batch metrics." :
          "Waiting for a completed detector batch."}</Notice>}
    </section>
  </div>;
}

export function Coverage({dashboard, catalog}: {dashboard: Dashboard; catalog?: Catalog}) {
  return <>
    <PageHeading title="Data coverage" description="What the certificate feed and historical processing runs contain."/>
    <div className="coverage-grid">
      <section className="panel evidence-panel"><PanelHeading title="Live feed"/>
        <dl className="brand-details"><dt>Observed through (UTC)</dt><dd>{timeLabel(dashboard.live.data_through, true)}</dd>
          <dt>Individual domain alerts</dt><dd>{dashboard.domain_feed.published ? "Published" : "Awaiting updated worker"}</dd>
          <dt>Campaign detections</dt><dd>{formatNumber(dashboard.live.campaign_count ??
            dashboard.campaigns.filter((row) => row.source === "live").length)}
            {dashboard.live.campaign_count == null ? " currently published" : " retained"}</dd>
          <dt>Tile checkpoint</dt><dd>{formatNumber(dashboard.live.processed_tiles)} tiles processed</dd></dl>
      </section>
      <section className="panel evidence-panel"><PanelHeading title="Historical campaign run"/>
        {dashboard.run_id ? <dl className="brand-details"><dt>Run</dt><dd>{dashboard.run_id}</dd>
          <dt>Observed sites</dt><dd>{formatNumber(Number(dashboard.metrics.target_unique_sites))}</dd>
          <dt>Shortlisted campaigns</dt><dd>{formatNumber(Number(dashboard.metrics.shortlisted_campaigns))}</dd>
          <dt>Domain matches</dt><dd>{formatNumber(Number(dashboard.metrics.target_suspicious_sites))}</dd></dl> :
          <Notice>No historical campaign run is available.</Notice>}
      </section>
    </div>
    <section className="panel inbox-panel"><PanelHeading title="Historical parsing runs"/>
      {catalog?.runs.length ? <div className="scroll-table"><table><thead><tr><th scope="col">Window</th><th scope="col">Tiles</th><th scope="col">Entries</th>
        <th scope="col">Certificates</th><th scope="col">Duration</th></tr></thead><tbody>
        {catalog.runs.map((run) => <tr key={run.number}><td>{run.window}</td><td>{formatNumber(run.tiles)}</td>
          <td>{formatNumber(run.entries)}</td><td>{formatNumber(run.certs)}</td><td>{run.duration}</td></tr>)}
      </tbody></table></div> : <Notice>No historical parsing run is available.</Notice>}
    </section>
  </>;
}
