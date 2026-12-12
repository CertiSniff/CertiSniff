import { useEffect, useRef, type ReactNode } from "react";
import { ArrowUpRight, X } from "lucide-react";
import { assessment, nameOf, outcomes, timeLabel, lastSeen, type Alert } from "./model";

export function PageHeading({title, description, actions}: {title: string; description?: string; actions?: ReactNode}) {
  return <div className="page-heading">
    <div><h1>{title}</h1>{description && <p>{description}</p>}</div>
    {actions && <div className="heading-actions">{actions}</div>}
  </div>;
}

export function PanelHeading({title, children}: {title: string; children?: ReactNode}) {
  return <div className="panel-heading"><h2>{title}</h2>{children}</div>;
}

export function Notice({children, error = false, action}: {children: ReactNode; error?: boolean; action?: ReactNode}) {
  return <div className={error ? "notice error" : "notice"} role={error ? "alert" : undefined}>{children}{action}</div>;
}

export function Badge({alert}: {alert: Alert}) {
  const signal = assessment(alert);
  const outcome = alert.decision.outcome;
  return <span className="badge" data-tone={outcome === "legitimate" ? "positive" : outcome === "suspicious" ? "danger" :
    outcome ? "neutral" : signal.tone}>{outcome ? outcomes[outcome] : signal.label}</span>;
}

export function alertHref(alert: Alert, from?: string, back?: string) {
  const route = new URLSearchParams({view: "alert", alert: alert.key});
  if (from) route.set("from", from);
  if (back) route.set("back", back);
  return "/?" + route.toString();
}

export function AlertIdentity({alert, from, back}: {alert: Alert; from?: string; back?: string}) {
  return <a className="alert-identity" href={alertHref(alert, from, back)}>
    <span className="alert-glyph" aria-hidden="true" data-kind={alert.kind}>{alert.brand.slice(0, 2).toUpperCase()}</span>
    <span><strong>{nameOf(alert)}</strong><small>{alert.kind === "campaign" ?
      alert.pattern === "{brand}" ? "Exact brand name across suffixes" : "Shared naming pattern" :
      alert.brand + " / Individual domain"}</small></span>
  </a>;
}

export function AlertTable({items, from, back, compact = false}: {items: Alert[]; from?: string; back?: string; compact?: boolean}) {
  return <div className="scroll-table"><table className={compact ? "alert-table compact" : "alert-table"}>
    <thead><tr><th scope="col">Detection</th><th scope="col">Assessment</th>{!compact && <th scope="col">Domains</th>}<th scope="col">Last seen (UTC)</th></tr></thead>
    <tbody>{items.map((alert) => <tr key={alert.key}>
      <td><AlertIdentity alert={alert} from={from} back={back}/></td>
      <td><Badge alert={alert}/></td>
      {!compact && <td>{alert.kind === "campaign" ? alert.site_count.toLocaleString("en-US") : 1}</td>}
      <td><time dateTime={lastSeen(alert)}>{timeLabel(lastSeen(alert), !compact)}</time></td>
    </tr>)}</tbody>
  </table></div>;
}

export function DetailLink({href, children}: {href: string; children: ReactNode}) {
  return <a className="detail-link" href={href}>{children}<ArrowUpRight size={14} aria-hidden="true"/></a>;
}

export function Modal({title, children, close}: {title: string; children: ReactNode; close: () => void}) {
  const element = useRef<HTMLDialogElement>(null);
  useEffect(() => {
    const dialog = element.current;
    if (!dialog) return;
    dialog.showModal();
    return () => { if (dialog.open) dialog.close(); };
  }, []);
  return <dialog ref={element} aria-label={title} onCancel={(event) => {event.preventDefault(); close();}}>
    <div className="modal-title"><h2>{title}</h2><button className="icon-button" aria-label="Close dialog" onClick={close}><X size={19}/></button></div>
    {children}
  </dialog>;
}
