"use client";

import React, { useCallback, useEffect, useState } from "react";
import {
  CalendarClock, Plus, Play, Pause, Trash2, RefreshCw, CheckCircle2,
  XCircle, History, ShieldAlert, Clock,
} from "lucide-react";
import { api, relTime } from "@/lib/api";
import { useApp } from "@/lib/store";

export default function SchedulerPage() {
  const app = useApp();
  const [tasks, setTasks] = useState<any[]>([]);
  const [history, setHistory] = useState<any[]>([]);
  const [text, setText] = useState("");
  const [tz, setTz] = useState("");
  const [preview, setPreview] = useState<any>(null);
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    setTz(Intl.DateTimeFormat().resolvedOptions().timeZone || "UTC");
  }, []);

  const load = useCallback(async () => {
    try {
      const [t, h] = await Promise.all([api<any[]>("/api/schedules"), api<any[]>("/api/schedules/history?limit=25")]);
      setTasks(t);
      setHistory(h);
    } catch (e: any) {
      app.toast(e.message, "error");
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  useEffect(() => {
    load();
    const timer = setInterval(load, 10000);
    return () => clearInterval(timer);
  }, [load]);

  const requestCreate = async () => {
    if (!text.trim()) return app.toast("Describe the schedule first", "error");
    setBusy(true);
    try {
      const res = await api<any>("/api/schedules", {
        method: "POST",
        json: { text, timezone: tz, confirm: false },
      });
      if (res.created) {
        app.toast("Scheduled", "ok");
        setText("");
        setPreview(null);
        load();
      } else {
        setPreview(res);
      }
    } catch (e: any) {
      app.toast(e.message, "error");
    } finally {
      setBusy(false);
    }
  };

  const confirmCreate = async () => {
    setBusy(true);
    try {
      const res = await api<any>("/api/schedules", {
        method: "POST",
        json: { text, timezone: tz, confirm: true },
      });
      if (res.created) {
        app.toast(res.task.requires_approval ? "Saved — approve it to enable" : "Scheduled", "ok");
        setText("");
        setPreview(null);
        load();
      }
    } catch (e: any) {
      app.toast(e.message, "error");
    } finally {
      setBusy(false);
    }
  };

  const act = async (task: any, action: string) => {
    try {
      if (action === "delete") {
        if (!confirm(`Delete "${task.name}"?`)) return;
        await api(`/api/schedules/${task.id}`, { method: "DELETE" });
      } else if (action === "run") {
        await api(`/api/schedules/${task.id}/run`, { method: "POST" });
        app.toast("Task ran", "ok");
      } else if (action === "approve") {
        await api(`/api/schedules/${task.id}/approve?approved=true`, { method: "POST" });
      } else {
        await api(`/api/schedules/${task.id}/${action}`, { method: "POST" });
      }
      load();
    } catch (e: any) {
      app.toast(e.message, "error");
    }
  };

  const upcoming = [...tasks]
    .filter((t) => t.enabled && !t.paused && t.next_run)
    .sort((a, b) => String(a.next_run).localeCompare(String(b.next_run)))
    .slice(0, 8);

  return (
    <>
      <div className="topbar">
        <div>
          <div className="topbar-title">Scheduler</div>
          <div className="topbar-sub">Natural-language tasks · timezone aware · persistent · runs in the background</div>
        </div>
        <button className="btn" onClick={load}><RefreshCw size={13} /> Refresh</button>
      </div>

      <div className="workspace">
        <div className="workspace-pad">
          <div className="card" style={{ marginBottom: 18 }}>
            <div className="row gap-8" style={{ marginBottom: 10 }}>
              <CalendarClock size={16} />
              <span className="strong">New scheduled task</span>
            </div>
            <textarea
              className="textarea"
              rows={2}
              value={text}
              onChange={(e) => setText(e.target.value)}
              placeholder='Try: "remind me to check my emails every morning at 9" or "generate a project report every Friday at 4pm"'
            />
            <div className="row gap-8 mt-8 wrap">
              <input className="input mono" style={{ maxWidth: 260 }} value={tz} onChange={(e) => setTz(e.target.value)} placeholder="Timezone" />
              <button className="btn btn-primary" onClick={requestCreate} disabled={busy}>
                {busy ? <span className="spinner" /> : <Plus size={13} />} Preview schedule
              </button>
            </div>
            {preview && (
              <div className="card mt-12" style={{ borderColor: "color-mix(in srgb, var(--warn) 40%, var(--border))" }}>
                <div className="row gap-8" style={{ marginBottom: 6 }}>
                  <ShieldAlert size={14} style={{ color: "var(--warn)" }} />
                  <span className="strong small">Please confirm</span>
                </div>
                <div className="small muted">{preview.reason}</div>
                <div className="small mt-8">
                  <b>When:</b> {preview.preview?.when_text} · <b>Action:</b> {preview.preview?.name} ({preview.preview?.kind})
                </div>
                {preview.preview?.sensitive && (
                  <div className="tiny mt-8" style={{ color: "var(--warn)" }}>
                    Sensitive action — it will be saved disabled until you approve it.
                  </div>
                )}
                <div className="row gap-8 mt-12">
                  <button className="btn btn-primary" onClick={confirmCreate} disabled={busy}>Confirm &amp; save</button>
                  <button className="btn" onClick={() => setPreview(null)}>Cancel</button>
                </div>
              </div>
            )}
          </div>

          <div className="grid grid-3" style={{ marginBottom: 18 }}>
            <div className="stat-card">
              <div className="row gap-4 stat-label"><Clock size={13} /> Tasks</div>
              <div className="stat-value">{tasks.length}</div>
            </div>
            <div className="stat-card">
              <div className="row gap-4 stat-label"><Play size={13} /> Enabled</div>
              <div className="stat-value">{tasks.filter((t) => t.enabled && !t.paused).length}</div>
            </div>
            <div className="stat-card">
              <div className="row gap-4 stat-label"><ShieldAlert size={13} /> Awaiting approval</div>
              <div className="stat-value">{tasks.filter((t) => t.requires_approval && !t.approved).length}</div>
            </div>
          </div>

          {upcoming.length > 0 && (
            <div className="card" style={{ marginBottom: 18 }}>
              <div className="strong small" style={{ marginBottom: 8 }}>Upcoming</div>
              {upcoming.map((t) => (
                <div key={t.id} className="ctx-row">
                  <span className="truncate small">{t.name}</span>
                  <span className="tiny muted mono">{t.next_run ? new Date(t.next_run).toLocaleString() : "—"}</span>
                </div>
              ))}
            </div>
          )}

          {tasks.length === 0 ? (
            <div className="empty-state">
              <div className="empty-icon"><CalendarClock size={20} /></div>
              <div className="strong">No scheduled tasks</div>
              <div className="small muted mt-8">Describe a schedule above and confirm it.</div>
            </div>
          ) : (
            <div style={{ display: "flex", flexDirection: "column", gap: 10 }}>
              {tasks.map((t) => (
                <div key={t.id} className="card">
                  <div className="row-between wrap gap-8">
                    <div style={{ minWidth: 0 }}>
                      <div className="strong" style={{ fontSize: 13.5 }}>{t.name}</div>
                      <div className="tiny faint">
                        <span className="mono">{t.kind}</span> · {t.when} · {t.timezone}
                        {t.last_error ? <span style={{ color: "var(--danger)" }}> · {t.last_error}</span> : null}
                      </div>
                    </div>
                    <div className="row gap-4 wrap">
                      <span className={`badge tiny ${t.enabled && !t.paused ? "badge-ok" : ""}`}>
                        {t.paused ? "paused" : t.enabled ? "enabled" : "disabled"}
                      </span>
                      {t.requires_approval && !t.approved && (
                        <button className="btn btn-sm" onClick={() => act(t, "approve")}>Approve</button>
                      )}
                      <button className="btn btn-sm" onClick={() => act(t, "run")} title="Run now"><Play size={12} /></button>
                      {t.paused || !t.enabled ? (
                        <button className="btn btn-sm" onClick={() => act(t, "resume")} title="Resume"><Play size={12} /> Resume</button>
                      ) : (
                        <button className="btn btn-sm" onClick={() => act(t, "pause")} title="Pause"><Pause size={12} /> Pause</button>
                      )}
                      <button className="icon-btn icon-btn-sm" style={{ color: "var(--danger)" }} onClick={() => act(t, "delete")} aria-label="Delete"><Trash2 size={14} /></button>
                    </div>
                  </div>
                  <div className="row wrap gap-12 mt-12 tiny">
                    <span className="faint">Last: <span className="muted">{t.last_run ? relTime(t.last_run) : "never"}</span></span>
                    <span className="faint">Next: <span className="muted">{t.next_run ? new Date(t.next_run).toLocaleString() : "—"}</span></span>
                    <span className="faint">Status: <span className="muted">{t.last_status || "new"}</span></span>
                    <span className="faint">Retries: <span className="muted">{t.retry_count}/{t.retries}</span></span>
                  </div>
                </div>
              ))}
            </div>
          )}

          <div className="row gap-8" style={{ marginTop: 24, marginBottom: 10 }}>
            <History size={15} />
            <span className="strong small">Run history</span>
          </div>
          {history.length === 0 ? (
            <div className="small muted">No scheduled runs yet.</div>
          ) : (
            <div className="card" style={{ padding: 0, overflow: "hidden" }}>
              <table className="table">
                <thead><tr><th>Started</th><th>Status</th><th>Attempt</th><th>Output</th></tr></thead>
                <tbody>
                  {history.map((r) => (
                    <tr key={r.id}>
                      <td className="tiny muted" style={{ whiteSpace: "nowrap" }}>{relTime(r.started_at)}</td>
                      <td>
                        <span className={`badge tiny ${r.status === "done" ? "badge-ok" : r.status === "error" ? "badge-danger" : ""}`}>
                          {r.status === "done" ? <CheckCircle2 size={9} /> : r.status === "error" ? <XCircle size={9} /> : null} {r.status}
                        </span>
                      </td>
                      <td className="tiny">{r.attempt}</td>
                      <td className="tiny muted truncate" style={{ maxWidth: 520 }}>{r.error || r.output || "—"}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
        </div>
      </div>
    </>
  );
}
