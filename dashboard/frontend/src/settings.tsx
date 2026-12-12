import { ArrowUpRight, Download, Globe2, ListFilter, Plus, Search, ShieldCheck, Trash2, X } from "lucide-react";
import { useState, type FormEvent } from "react";
import { post } from "./api";
import { RuleForm } from "./case";
import { brandKey, formatNumber, hostname, humanize, type Analyst, type Brand, type Rule } from "./model";
import { Modal, Notice, PageHeading, PanelHeading } from "./ui";

const prefix = "certisniff.watchlist.v1:/intel/:";
const fields = ["brand", "bucket", "official_domains", "aliases", "context_required"] as const;

export function localBrands(): Brand[] {
  try {
    return Object.keys(localStorage).filter((key) => key.startsWith(prefix)).flatMap((key) => {
      try {
        const row = JSON.parse(localStorage.getItem(key) ?? "null");
        return row && fields.every((field) => field === "context_required" || typeof row[field] === "string") ? [row as Brand] : [];
      } catch { return []; }
    });
  } catch { return []; }
}

function validate(form: FormData, brands: Brand[]): Brand {
  const brand = String(form.get("brand") ?? "").trim();
  if (!brand || brands.some((row) => brandKey(row.brand) === brandKey(brand))) throw new Error(brand ? "This brand is already monitored." : "Enter a brand name.");
  const bucket = String(form.get("bucket") ?? "").trim().toLowerCase().replace(/[ _-]+/g, "_");
  if (!/^[a-z0-9]+(?:_[a-z0-9]+)*$/.test(bucket)) throw new Error("Use letters and numbers for the industry.");
  const terms = (name: string) => [...new Set(String(form.get(name) ?? "").toLowerCase().split(/[;,]/).map((word) => word.trim()).filter(Boolean))];
  const domains = terms("domains").map((raw) => {
    const result = hostname(raw);
    if (!result || result.length > 253 || /[/@:#?%\\]/.test(raw) || !/[a-z]/.test(result.split(".").at(-1) ?? "") ||
      !result.split(".").every((label) => /^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$/.test(label)))
      throw new Error("Enter bare hostnames such as example.com.");
    return result;
  });
  const aliases = terms("aliases");
  if (!domains.length || !aliases.length || !aliases.every((alias) => /^[a-z0-9][a-z0-9-]{1,61}[a-z0-9]$/.test(alias)))
    throw new Error("Provide domains and aliases of 3–63 letters, digits, or hyphens.");
  return {brand, bucket, official_domains: [...new Set(domains)].join(";"), aliases: aliases.join(";"),
    context_required: form.get("context") ? "TRUE" : "FALSE"};
}

function exportBrands(brands: Brand[]) {
  const escape = (value: string) => '"' + value.replace(/^[=+@\-\t\r]/, "'$&").replaceAll('"', '""') + '"';
  const rows = [fields, ...brands.map((row) => fields.map((key) => row[key] ?? ""))];
  const url = URL.createObjectURL(new Blob([rows.map((row) => row.map(escape).join(",")).join("\r\n")], {type: "text/csv;charset=UTF-8"}));
  const link = document.createElement("a");
  link.href = url;
  link.download = "certisniff-watchlist.csv";
  link.click();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}

export function Watchlist({brands, selectedBrand, onAdd}: {brands: Brand[]; selectedBrand?: string; onAdd: (brand: Brand) => void}) {
  const [query, setQuery] = useState(selectedBrand ?? "");
  const [industry, setIndustry] = useState("all");
  const [page, setPage] = useState(0);
  const [editing, setEditing] = useState(false);
  const [inspect, setInspect] = useState<Brand>();
  const [error, setError] = useState("");
  const [message, setMessage] = useState("");
  const industries = [...new Set(brands.map((row) => row.bucket))].sort();
  const filtered = brands.filter((row) => (industry === "all" || row.bucket === industry) &&
    [row.brand, row.official_domains, row.aliases].some((value) => value.toLowerCase().includes(query.toLowerCase().trim())));
  const limit = 15;
  const start = Math.min(page, Math.max(0, Math.ceil(filtered.length / limit) - 1)) * limit;

  function add(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    try {
      const row = validate(new FormData(event.currentTarget), brands);
      try {
        localStorage.setItem(prefix + brandKey(row.brand), JSON.stringify(row));
        setMessage("Brand saved in this browser. Export the updated watchlist to use it in a detector run.");
      } catch {
        setMessage("Brand is available for this session. Export the watchlist to keep a copy.");
      }
      onAdd(row);
      setQuery(row.brand);
      setIndustry("all");
      setPage(0);
      setEditing(false);
    } catch (problem) {setError(problem instanceof Error ? problem.message : "Could not add brand.");}
  }

  const hostnameCount = brands.reduce((sum, row) => sum + row.official_domains.split(";").filter(Boolean).length, 0);
  const groups = industries.map((key) => ({key, count: brands.filter((row) => row.bucket === key).length}))
    .sort((a, b) => b.count - a.count || a.key.localeCompare(b.key));
  const maxGroup = Math.max(1, ...groups.map(({count}) => count));

  function pickIndustry(value: string) {
    setIndustry(value);
    setPage(0);
    setInspect(undefined);
  }

  return <div className="registry-page">
    <PageHeading title="Brand watchlist" description="Find a monitored brand and review the hostnames and aliases used to match it."
      actions={<><button className="button" onClick={() => exportBrands(brands)} disabled={!brands.length}><Download size={16}/> Export CSV</button>
        <button className="button primary" onClick={() => {setError(""); setEditing(true);}}><Plus size={16}/> Add brand</button></>}/>
    {message && <p className="notice" role="status">{message}</p>}
    <div className="registry-workspace">
      <section className="panel registry-table-panel">
        <div className="registry-toolbar">
          <label className="registry-search">
            <Search size={18} aria-hidden="true"/><span className="visually-hidden">Search watchlist</span>
            <input type="search" placeholder="Search brands, hostnames, or aliases" value={query} onChange={(e) => {
              setQuery(e.target.value); setPage(0); setInspect(undefined);
            }}/>
          </label>
          <span className="registry-result-count">{formatNumber(filtered.length)} {filtered.length === 1 ? "brand" : "brands"}</span>
        </div>
        {filtered.length ? <div className="scroll-table registry-table-scroll">
          <table className="registry-table">
            <thead><tr><th scope="col">Monitored brand</th><th scope="col">Industry</th><th scope="col">Official hostname</th><th scope="col">Aliases</th></tr></thead>
            <tbody>{filtered.slice(start, start + limit).map((row) => <tr key={row.brand} data-selected={inspect?.brand === row.brand}>
              <td><button type="button" className="registry-brand" aria-pressed={inspect?.brand === row.brand} onClick={() => setInspect(row)}>
                <span className="registry-monogram" aria-hidden="true">{row.brand.slice(0, 2).toUpperCase()}</span>
                <strong>{row.brand}</strong>
              </button></td>
              <td><span className="registry-industry">{humanize(row.bucket)}</span></td>
              <td><code>{row.official_domains.split(";")[0]}</code></td><td>{row.aliases.split(";").length}</td>
            </tr>)}</tbody>
          </table>
        </div> : <Notice action={<button className="button" onClick={() => {setQuery(""); pickIndustry("all");}}>Clear filters</button>}>No brands match the current filters.</Notice>}
        {filtered.length > 0 && <div className="pagination"><span>{start + 1} to {Math.min(start + limit, filtered.length)} of {formatNumber(filtered.length)}</span><div>
          <button className="button" disabled={!start} onClick={() => {setInspect(undefined); setPage(start / limit - 1);}}>Previous</button>
          <button className="button" disabled={start + limit >= filtered.length} onClick={() => {setInspect(undefined); setPage(start / limit + 1);}}>Next</button></div></div>}
      </section>
      <aside className="registry-aside" aria-label={inspect ? "Selected brand" : "Industry coverage"}>
        {inspect ? <section className="panel registry-detail" aria-labelledby="registry-detail-title">
          <div className="registry-detail-heading">
            <span className="registry-monogram" aria-hidden="true">{inspect.brand.slice(0, 2).toUpperCase()}</span>
            <div><h2 id="registry-detail-title">{inspect.brand}</h2><span>{humanize(inspect.bucket)}</span></div>
            <button className="icon-button" type="button" aria-label="Close brand details" onClick={() => setInspect(undefined)}><X size={16}/></button>
          </div>
          <div className="registry-section"><h3>Official hostnames</h3><ul>{inspect.official_domains.split(";").filter(Boolean).map((domain) => <li key={domain}><Globe2 size={14} aria-hidden="true"/><code>{domain}</code></li>)}</ul></div>
          <div className="registry-section"><h3>Matching aliases</h3><div className="alias-chips">{inspect.aliases.split(";").filter(Boolean).map((alias) => <code key={alias}>{alias}</code>)}</div></div>
          <div className="registry-section"><h3>Require context word</h3><p>{inspect.context_required === "TRUE" ? "Yes" : "No"}</p></div>
          <a className="button primary" href={"/?view=search&q=" + encodeURIComponent(inspect.brand)}>Search detections <ArrowUpRight size={15}/></a>
        </section> : <section className="panel registry-coverage">
          <PanelHeading title="Industry coverage"><ListFilter size={17} aria-hidden="true"/></PanelHeading>
          <div className="registry-totals"><div><strong>{formatNumber(brands.length)}</strong><span>Monitored brands</span></div><div><strong>{formatNumber(hostnameCount)}</strong><span>Official hostnames</span></div></div>
          <div className="registry-groups">
            <button type="button" className="registry-group registry-all" aria-pressed={industry === "all"} onClick={() => pickIndustry("all")}>
              <span>All industries</span><strong>{formatNumber(brands.length)}</strong>
            </button>
            {groups.map(({key, count}) => <button key={key} type="button" className="registry-group" aria-pressed={industry === key} onClick={() => pickIndustry(key)}>
              <span>{humanize(key)}</span><strong>{formatNumber(count)}</strong>
              <i className="registry-track" aria-hidden="true"><i style={{width: (count / maxGroup * 100) + "%"}}/></i>
            </button>)}
          </div>
        </section>}
      </aside>
    </div>
    {editing && <Modal title="Add monitored brand" close={() => setEditing(false)}>
      <form className="form" onSubmit={add}>
        <label>Brand name<input name="brand" required maxLength={120}/></label>
        <label>Industry<input name="bucket" list="industries" required maxLength={80}/></label>
        <datalist id="industries">{industries.map((key) => <option key={key} value={humanize(key)}/>)}</datalist>
        <label>Official hostnames<input name="domains" placeholder="example.com; example.co.uk" required/></label>
        <label>Matching aliases<input name="aliases" required/></label>
        <label className="checkbox"><input type="checkbox" name="context"/> Require a context word</label>
        {error && <Notice error>{error}</Notice>}
        <button className="button primary">Save brand</button>
      </form>
    </Modal>}
  </div>;
}

export function Allowlist({analyst, onAnalyst}: {analyst: Analyst; onAnalyst: (value: Analyst) => void}) {
  const [editing, setEditing] = useState(false);
  const [removing, setRemoving] = useState<Rule>();
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  async function remove() {
    if (!removing) return;
    setBusy(true);
    try {
      onAnalyst(await post<Analyst>("/api/allowlist", {...removing, action: "remove"}));
      setRemoving(undefined);
    } catch (problem) {setError(problem instanceof Error ? problem.message : "Could not remove rule.");}
    finally {setBusy(false);}
  }
  return <>
    <PageHeading title="Allowlist" description="Suppress verified hostnames for a specific monitored brand."
      actions={<button className="button primary" onClick={() => setEditing(true)}><Plus size={16}/> Add rule</button>}/>
    <section className="panel inbox-panel">
      <PanelHeading title="Hostname rules"><ShieldCheck size={18} aria-hidden="true"/></PanelHeading>
      {analyst.allowlist.length ? <div className="scroll-table"><table><thead><tr><th scope="col">Hostname</th><th scope="col">Brand</th><th scope="col">Verification note</th><th scope="col">Action</th></tr></thead>
        <tbody>{analyst.allowlist.map((rule) => <tr key={rule.brand + "|" + rule.domain}><td><code>{rule.domain}</code></td>
          <td>{rule.brand}</td><td>{rule.reason}</td><td><button className="button quiet" onClick={() => {setError(""); setRemoving(rule);}}
            aria-label={"Remove rule for " + rule.domain}><Trash2 size={15}/> Remove</button></td></tr>)}</tbody></table></div> :
        <Notice>No domains are allowlisted.</Notice>}
    </section>
    {editing && <Modal title="Add allowlist rule" close={() => setEditing(false)}><RuleForm onSaved={(value) => {onAnalyst(value); setEditing(false);}}/></Modal>}
    {removing && <Modal title="Remove allowlist rule" close={() => setRemoving(undefined)}>
      <p>{removing.domain} may appear in detections for {removing.brand} again.</p>
      {error && <Notice error>{error}</Notice>}
      <button className="button primary" disabled={busy} onClick={() => void remove()}>{busy ? "Removing…" : "Remove rule"}</button>
    </Modal>}
  </>;
}
