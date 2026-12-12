import { ReactNode } from "react";

/** Shared, presentation-only building blocks for the role consoles. */

export function PageHeader({ eyebrow, title, description, actions }: {
  eyebrow?: string; title: string; description?: ReactNode; actions?: ReactNode;
}) {
  return (
    <header className="page-header">
      <div>
        {eyebrow && <div className="eyebrow">{eyebrow}</div>}
        <h1>{title}</h1>
        {description && <p>{description}</p>}
      </div>
      {actions && <div className="btn-row">{actions}</div>}
    </header>
  );
}

/** A KPI tile. With ``onClick`` it becomes a button that drills into the detail behind the number. */
export function StatCard({ label, value, hint, onClick, active }: {
  label: string; value: ReactNode; hint?: ReactNode; onClick?: () => void; active?: boolean;
}) {
  const body = (
    <>
      <div className="stat-label">{label}</div>
      <div className="stat-value">{value}</div>
      {hint && <div className="stat-hint">{hint}</div>}
    </>
  );
  if (!onClick) return <div className="stat-card">{body}</div>;
  return (
    <button type="button" className={`stat-card stat-card-action${active ? " active" : ""}`} onClick={onClick}
            aria-pressed={active}>
      {body}
      <span className="stat-drill" aria-hidden="true">View details \u2192</span>
    </button>
  );
}

export function Section({ title, badge, label, children, actions }: {
  title: string; badge?: ReactNode; label?: string; children: ReactNode; actions?: ReactNode;
}) {
  return (
    <section className="drawer-section" aria-label={label}>
      <div className="card-header">
        <h3>{title}</h3>
        <div className="btn-row">
          {badge !== undefined && <span className="badge">{badge}</span>}
          {actions}
        </div>
      </div>
      {children}
    </section>
  );
}

export function EmptyState({ title, children }: { title: string; children?: ReactNode }) {
  return (
    <div className="empty-state">
      <strong>{title}</strong>
      {children}
    </div>
  );
}

export type Column<T> = { key: string; header: string; render: (row: T) => ReactNode; primary?: boolean };

export function DataTable<T>({ rows, columns, rowKey, onRowClick, label, empty }: {
  rows: T[]; columns: Column<T>[]; rowKey: (row: T) => string; onRowClick?: (row: T) => void;
  label?: string; empty?: string;
}) {
  if (rows.length === 0) return <EmptyState title={empty ?? "Nothing here yet"} />;
  return (
    <div className="data-table-wrap">
      <table className="data-table" aria-label={label}>
        <thead>
          <tr>{columns.map((column) => <th key={column.key} scope="col">{column.header}</th>)}</tr>
        </thead>
        <tbody>
          {rows.map((row) => (
            <tr key={rowKey(row)} className={onRowClick ? "clickable" : undefined}
                onClick={onRowClick ? () => onRowClick(row) : undefined}>
              {columns.map((column) => (
                <td key={column.key} className={column.primary ? "cell-primary" : undefined}>{column.render(row)}</td>
              ))}
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

const STATUS_TONE: Record<string, "ok" | "warn" | "err" | "accent"> = {
  COMPLETED: "ok", ACCEPTED: "ok", APPROVED: "ok", EVALUATED: "ok", SUCCEEDED: "ok", ACTIVE: "ok", ALLOWED: "ok",
  REVIEW_PENDING: "warn", PENDING: "warn", DRAFT: "warn", AWAITING_APPROVAL: "warn", INVITED: "warn",
  FAILED: "err", REJECTED: "err", BLOCKED: "err", CANCELLED: "err", DENIED: "err", CORRUPT: "err",
};

export function StatusBadge({ status }: { status: string | null | undefined }) {
  if (!status) return <span className="badge">—</span>;
  const tone = STATUS_TONE[status] ?? "accent";
  return <span className={`badge ${tone}`}>{status.replace(/_/g, " ")}</span>;
}
