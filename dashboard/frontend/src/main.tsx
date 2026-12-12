import { StrictMode, useMemo, useState } from "react";
import { createRoot } from "react-dom/client";
import { Activity, ChevronDown, CircleCheck, LayoutDashboard, ListTodo, Search, Shield, WifiOff } from "lucide-react";
import { useResource } from "./api";
import { brandKey, buildWorkspace, type Analyst, type BatchFindings, type Brand, type Catalog, type Dashboard, type Telemetry } from "./model";
import { Overview } from "./overview";
import { Inbox } from "./inbox";
import { AlertDetail } from "./case";
import { Allowlist, localBrands, Watchlist } from "./settings";
import { Coverage, Pipeline } from "./pipeline";
import { Notice, PageHeading } from "./ui";
import "./styles.css";

const route = new URLSearchParams(location.search);
const requestedView = route.get("view");
const view = route.has("alert") ? "alert" : requestedView ??
  (route.has("q") || route.has("domain") || route.has("brand") ? "search" :
    route.has("status") || route.has("type") ? "inbox" : "overview");
const tabs = [
  {id: "overview", name: "Overview", icon: LayoutDashboard},
  {id: "inbox", name: "Alert inbox", icon: ListTodo},
  {id: "search", name: "Domain search", icon: Search},
  {id: "pipeline", name: "Live pipeline", icon: Activity},
];
const settings = [{id: "watchlist", name: "Brand watchlist"}, {id: "allowlist", name: "Allowlist"}, {id: "data", name: "Data coverage"}];

function Navigation({status}: {status?: string}) {
  const [open, setOpen] = useState(false);
  const current = view === "alert" ? route.get("from") ?? "inbox" : view;
  return <header className="product-header">
    <div className="product-nav">
      <a className="wordmark" href="/" aria-label="CertiSniff overview"><span className="product-mark"><Shield size={17} aria-hidden="true"/></span>CertiSniff</a>
      <nav aria-label="Workspace">
        {tabs.map(({id, name, icon: Icon}) => <a href={id === "overview" ? "/" : "/?view=" + id} key={id} aria-current={current === id ? "page" : undefined}>
          <Icon size={16} aria-hidden="true"/><span>{name}</span></a>)}
        <details className="nav-dropdown" open={open} onToggle={(event) => setOpen(event.currentTarget.open)}
          onKeyDown={(event) => {if (event.key === "Escape") {setOpen(false); event.currentTarget.querySelector("summary")?.focus();}}}>
          <summary><span>Manage</span><ChevronDown size={15} aria-hidden="true"/></summary>
          {open && <div className="nav-flyout">{settings.map(({id, name}) => <a href={"/?view=" + id} key={id} aria-current={current === id ? "page" : undefined}>{name}</a>)}</div>}
        </details>
      </nav>
      <div className="feed-status" data-status={status} role="status">
        {status === "connected" ? <CircleCheck size={16} aria-hidden="true"/> : <WifiOff size={16} aria-hidden="true"/>}
        <span>{status === "connected" ? "Live feed connected" : status === "stale" ? "Live feed delayed" :
          status === "waiting" ? "Historical data only" : status ? "Live feed unavailable" : "Connecting"}</span>
      </div>
    </div>
  </header>;
}

function Workspace() {
  const dashboard = useResource<Dashboard>("/api/dashboard", 5_000);
  const catalog = useResource<Catalog>("/api/catalog");
  const telemetry = useResource<Telemetry>("/api/pipeline", 15_000);
  const requestedAlert = route.get("alert");
  const detailParts = requestedAlert?.startsWith("domain:") ? requestedAlert.slice(7).split("|") : [];
  const [detailBrand, detailHost] = detailParts;
  const batchDetail = useResource<BatchFindings>(detailParts.length === 2 && detailHost && detailBrand ?
    "/api/domain-findings?" + new URLSearchParams({brand: detailBrand, hostname: detailHost, detail: "1"}) : undefined);
  const [drafts, setDrafts] = useState(localBrands);
  const brands = useMemo(() => {
    const bundled = catalog.data?.brands ?? [];
    const unique = new Map([...drafts, ...bundled].map((brand) => [brandKey(brand.brand), brand]));
    return [...unique.values()].sort((a, b) => a.brand.localeCompare(b.brand));
  }, [catalog.data, drafts]);
  const workspace = useMemo(() => dashboard.data ? buildWorkspace(dashboard.data, catalog.data, batchDetail.data) : undefined,
    [dashboard.data, catalog.data, batchDetail.data]);
  const record = requestedAlert ? workspace?.byKey.get(requestedAlert) : undefined;
  function updateAnalyst(value: Analyst) {
    dashboard.setData((current) => current ? {...current, analyst: value} : current);
    void dashboard.refresh();
  }
  let screen;
  if (view === "pipeline") screen = <Pipeline telemetry={telemetry.data} error={telemetry.error} refresh={() => void telemetry.refresh()}/>;
  else if (view === "watchlist") screen = catalog.loading ? <Loading/> :
    <Watchlist brands={brands} selectedBrand={route.get("brand") ?? undefined} onAdd={(row: Brand) => setDrafts((rows) => [...rows, row])}/>;
  else if (!dashboard.data || !workspace) screen = dashboard.error ?
    <div className="loading-view"><PageHeading title="Workspace unavailable"/><Notice error action={<button className="button" onClick={() => void dashboard.refresh()}>Retry</button>}>{dashboard.error}</Notice></div> :
    <Loading/>;
  else if (view === "overview") screen = <Overview dashboard={dashboard.data} campaigns={workspace.campaigns} alerts={workspace.visible} telemetry={telemetry.data}/>;
  else if (view === "inbox" || view === "search") screen = <Inbox alerts={view === "search" ? workspace.items : workspace.visible} dashboard={dashboard.data} brands={brands} search={view === "search"} route={route}/>;
  else if (view === "data") screen = <Coverage dashboard={dashboard.data} catalog={catalog.data}/>;
  else if (view === "allowlist") screen = <Allowlist analyst={dashboard.data.analyst} onAnalyst={updateAnalyst}/>;
  else if (view === "alert" && record) screen = <AlertDetail alert={record} route={route} onAnalyst={updateAnalyst}/>;
  else if (view === "alert" && batchDetail.loading) screen = <Loading/>;
  else if (view === "alert" && batchDetail.error) screen = <Notice error>{batchDetail.error}</Notice>;
  else screen = <div><PageHeading title="Alert unavailable"/><Notice action={<a className="button" href="/?view=inbox">Return to inbox</a>}>
    This alert may have left the live feed or been allowlisted.</Notice></div>;
  return <>
    <a className="skip-link" href="#workspace">Skip to workspace</a>
    <Navigation status={dashboard.error ? "unavailable" : dashboard.data?.live.status}/>
    <main id="workspace" className="workspace-shell">
      {dashboard.data && dashboard.error && <Notice error action={<button className="button" onClick={() => void dashboard.refresh()}>Retry</button>}>Showing the last available dashboard data.</Notice>}
      {catalog.error && ["watchlist", "data", "search"].includes(view) && <Notice error action={<button className="button" onClick={() => void catalog.refresh()}>Retry</button>}>{catalog.error}</Notice>}
      {screen}
    </main>
    <footer className="workspace-footer"><span>CertiSniff</span><a href="/?view=data">Data coverage</a></footer>
  </>;
}

function Loading() {
  return <div className="loading-view" aria-busy="true"><PageHeading title="Loading workspace"/>
    <div className="skeleton-layout" aria-hidden="true"><i/><i/><i/></div><p role="status">Reading the latest certificate snapshot.</p></div>;
}

createRoot(document.getElementById("root")!).render(<StrictMode><Workspace/></StrictMode>);
