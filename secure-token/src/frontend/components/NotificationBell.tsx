import { useCallback, useEffect, useRef, useState } from "react";
import { api } from "../api";
import { useLiveTick } from "../live";
import { badgeText } from "./notificationUtils";

export type NotificationItem = {
  notification_id: string;
  project_id: string | null;
  kind: string;
  title: string;
  body: string | null;
  link: string | null;
  created_at: string;
  read_at: string | null;
};

type NotificationList = { unread: number; items: NotificationItem[] };

/** Top-bar bell: unread count, a dropdown of recent notifications, mark one or all as read. Polls every 30 s. */
export function NotificationBell() {
  const [data, setData] = useState<NotificationList>({ unread: 0, items: [] });
  const [open, setOpen] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const box = useRef<HTMLDivElement>(null);
  const tick = useLiveTick(30000);

  const load = useCallback(async () => {
    try {
      setData(await api<NotificationList>("/api/v1/notifications?limit=20"));
      setError(null);
    } catch (err) {
      setError(err instanceof Error ? err.message : "could not load notifications");
    }
  }, []);

  useEffect(() => {
    const handle = window.setTimeout(() => void load(), 0);
    void tick;
    return () => window.clearTimeout(handle);
  }, [load, tick]);

  // The top-bar Refresh reloads the bell too.
  useEffect(() => {
    const onRefresh = () => void load();
    window.addEventListener("st:refresh", onRefresh);
    return () => window.removeEventListener("st:refresh", onRefresh);
  }, [load]);

  useEffect(() => {
    if (!open) return;
    const close = (event: MouseEvent) => {
      if (box.current && !box.current.contains(event.target as Node)) setOpen(false);
    };
    document.addEventListener("mousedown", close);
    return () => document.removeEventListener("mousedown", close);
  }, [open]);

  const markRead = async (id: string) => {
    await api(`/api/v1/notifications/${id}/read`, { method: "POST" });
    await load();
  };
  const markAll = async () => {
    await api("/api/v1/notifications/read-all", { method: "POST" });
    await load();
  };

  const badge = badgeText(data.unread);
  return (
    <div className="notification-bell" ref={box} style={{ position: "relative" }}>
      <button type="button" className={`icon-btn${open ? " active" : ""}`} onClick={() => setOpen((v) => !v)}
              aria-label={badge ? `Notifications, ${data.unread} unread` : "Notifications"} title="Notifications">
        <span aria-hidden="true">🔔</span>
        {badge && <span className="badge accent" data-testid="notification-badge">{badge}</span>}
      </button>
      {open && (
        <div role="dialog" aria-label="Notifications" className="notification-panel">
          <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", marginBottom: 6 }}>
            <strong>Notifications</strong>
            {data.unread > 0 && (
              <button type="button" className="btn-secondary" onClick={() => void markAll()}>Mark all read</button>
            )}
          </div>
          {error && <p role="alert">{error}</p>}
          {!error && data.items.length === 0 && <p>Nothing new.</p>}
          <ul style={{ listStyle: "none", margin: 0, padding: 0 }}>
            {data.items.map((n) => (
              <li key={n.notification_id} style={{ padding: "6px 4px", opacity: n.read_at ? 0.6 : 1,
                                                    borderTop: "1px solid var(--border-subtle)" }}>
                <div style={{ fontWeight: n.read_at ? 400 : 600 }}>{n.title}</div>
                {n.body && <div className="notification-body">{n.body}</div>}
                <div className="notification-meta">
                  <span>{new Date(n.created_at).toLocaleString()}</span>
                  {!n.read_at && (
                    <button type="button" className="btn-secondary" onClick={() => void markRead(n.notification_id)}>
                      Mark read
                    </button>
                  )}
                </div>
              </li>
            ))}
          </ul>
        </div>
      )}
    </div>
  );
}
