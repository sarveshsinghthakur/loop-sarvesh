"use client";

import React, { useEffect, useState } from "react";
import {
  ListChecks, RefreshCw, Clock, CheckCircle2, XCircle, Loader2, FileSearch,
  Wrench, CalendarClock, Activity,
} from "lucide-react";
import { api, relTime } from "@/lib/api";
import { useApp } from "@/lib/store";

const STATUS_BADGE: Record<string, string> = {
  done: "badge-ok", error: "badge-danger", running: "badge-low", queued: "badge-medium", awaiting_approval: "badge-medium", cancelled: "",
};

export default function TasksPage() {
  const app = useApp();
  const [tasks, setTasks] = useState<any[]>([]);
  const [audit, setAudit] = useState<any[]>([]);
  const [tab, setTab] = useState<"tasks" | "audit">("tasks");
  const [loading, setLoading] = useState(true);

  const load = async () => {
    setLoading(true);
    try {
      const [t, a] = await Promise.all([api<any[]>("/api/tasks?limit=80"), api<any[]>("/api/history/audit?limit=80")]);
      setTasks(t);
      setAudit(a);
    } catch (e: any) {
      app.toast(e.message, "error");
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => {
    load();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  // auto-refresh while any task is active
  useEffect(() => {
    const active = tasks.some((t) => t.status === "running" || t.status === "queued");
    if (!active) return;
    const timer = setInterval(async () => {
      try {
        setTasks(await api<any[]>("/api/tasks?limit=80"));
      } catch {}
    }, 1500);
    return () => clearInterval(timer);
  }, [tasks]);

  const running = tasks.filter((t) => t.status === "running" || t.status === "queued").length;

  return (
    <>
      <div className="topbar">
        <div>
          <div className="topbar-title">Task History</div>
          <div className="topbar-sub">Background jobs and the audit trail — everything the platform does is recorded locally</div>
        </div>
        <button className="btn" onClick={load}><RefreshCw size={13} /> Refresh</button>
      </div>

      <div className="workspace">
        <div className="workspace-pad">
          <div className="grid grid-3" style={{ marginBottom: 18 }}>
            <div className="stat-card">
              <div className="row gap-4 stat-label"><Activity size={13} /> Active</div>
              <div className="stat-value">{running}</div>
            </div>
            <div className="stat-card">
              <div className="row gap-4 stat-label"><CheckCircle2 size={13} /> Completed</div>
              <div className="stat-value">{tasks.filter((t) => t.status === "done").length}</div>
            </div>
            <div className="stat-card">
              <div className="row gap-4 stat-label"><XCircle size={13} /> Failed</div>
              <div className="stat-value">{tasks.filter((t) => t.status === "error").length}</div>
            </div>
          </div>

          <div className="tabs">
            <button className={`tab ${tab === "tasks" ? "active" : ""}`} onClick={() => setTab("tasks")}>Tasks ({tasks.length})</button>
            <button className={`tab ${tab === "audit" ? "active" : ""}`} onClick={() => setTab("audit")}>Audit log ({audit.length})</button>
          </div>

          {tab === "tasks" && (
            loading ? (
              <div className="row gap-8 muted small"><span className="spinner" /> Loading…</div>
            ) : tasks.length === 0 ? (
              <div className="empty-state">
                <div className="empty-icon"><ListChecks size={20} /></div>
                <div className="muted">No background tasks yet. Scans and remediations appear here.</div>
              </div>
            ) : (
              <div style={{ display: "flex", flexDirection: "column", gap: 8 }}>
                {tasks.map((t) => (
                  <div key={t.id} className="card" style={{ padding: 13 }}>
                    <div className="row-between wrap gap-8">
                      <div className="row gap-8" style={{ minWidth: 0 }}>
                        <span className="badge tiny">{t.kind}</span>
                        <span className="strong small truncate" style={{ maxWidth: 360 }}>{t.name}</span>
                      </div>
                      <div className="row gap-8">
                        <span className="tiny faint">{relTime(t.created_at)}</span>
                        <span className={`badge tiny ${STATUS_BADGE[t.status] ?? ""}`}>
                          {t.status === "running" ? <Loader2 size={9} className="spin" /> : t.status === "done" ? <CheckCircle2 size={9} /> : t.status === "error" ? <XCircle size={9} /> : <Clock size={9} />}
                          {t.status}
                        </span>
                      </div>
                    </div>
                    {(t.status === "running" || t.status === "queued") && (
                      <div className="progress" style={{ marginTop: 9 }}>
                        <div className="progress-bar" style={{ width: `${Math.max(4, (t.progress ?? 0) * 100)}%` }} />
                      </div>
                    )}
                    {t.error && <div className="tiny mt-8" style={{ color: "var(--danger)" }}>{t.error}</div>}
                    {t.result && Object.keys(t.result).length > 0 && (
                      <pre className="code mt-8" style={{ fontSize: 11, maxHeight: 140, overflow: "auto" }}>{JSON.stringify(t.result, null, 2)}</pre>
                    )}
                  </div>
                ))}
              </div>
            )
          )}

          {tab === "audit" && (
            audit.length === 0 ? (
              <div className="empty-state"><div className="empty-icon"><Clock size={20} /></div><div className="muted">No audit entries yet.</div></div>
            ) : (
              <div className="card" style={{ padding: 0, overflow: "hidden" }}>
                <table className="table">
                  <thead><tr><th>Time</th><th>Actor</th><th>Action</th><th>Detail</th></tr></thead>
                  <tbody>
                    {audit.map((r) => (
                      <tr key={r.id}>
                        <td className="tiny muted" style={{ whiteSpace: "nowrap" }}>{relTime(r.created_at)}</td>
                        <td><span className="badge tiny">{r.actor}</span></td>
                        <td className="small strong">{r.action}</td>
                        <td className="mono tiny muted truncate" style={{ maxWidth: 420 }}>{JSON.stringify(r.detail)}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )
          )}
        </div>
      </div>
    </>
  );
}
