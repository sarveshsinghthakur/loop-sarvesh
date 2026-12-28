"use client";

import React, { useCallback, useEffect, useState } from "react";
import {
  Clock, Plus, Trash2, Power, PowerOff, RefreshCw, X, CheckCircle2,
  AlertCircle, Timer, FileSearch, BarChart3, CalendarClock,
} from "lucide-react";
import { api, relTime } from "@/lib/api";
import { useApp } from "@/lib/store";

const KINDS = [
  { id: "scan", label: "Security scan", paramsHint: '{"path": "C:\\\\Users\\\\You\\\\Downloads", "recursive": true}', icon: <FileSearch size={12} /> },
  { id: "report", label: "Security report", paramsHint: "{}", icon: <BarChart3 size={12} /> },
];

const SCHED_TYPES = [
  { id: "interval", label: "Every N minutes" },
  { id: "daily", label: "Daily at HH:MM" },
  { id: "weekly", label: "Weekly" },
];

export default function AutomationPage() {
  const app = useApp();
  const [jobs, setJobs] = useState<any[]>([]);
  const [open, setOpen] = useState(false);
  const [loading, setLoading] = useState(true);

  const [name, setName] = useState("");
  const [kind, setKind] = useState("scan");
  const [scheduleType, setScheduleType] = useState("interval");
  const [minutes, setMinutes] = useState(60);
  const [hour, setHour] = useState(9);
  const [minute, setMinute] = useState(0);
  const [weekday, setWeekday] = useState(0);
  const [params, setParams] = useState('{\n  "path": "",\n  "recursive": true\n}');
  const [busy, setBusy] = useState(false);

  const load = useCallback(async () => {
    setLoading(true);
    try {
      setJobs(await api<any[]>("/api/scheduler"));
    } catch (e: any) {
      app.toast(e.message, "error");
    } finally {
      setLoading(false);
    }
  }, [app]);

  useEffect(() => {
    load();
  }, [load]);

  const create = async () => {
    if (!name.trim()) return app.toast("Name is required", "error");
    let parsed: any;
    try {
      parsed = params.trim() ? JSON.parse(params) : {};
    } catch {
      return app.toast("Params must be valid JSON", "error");
    }
    const schedule =
      scheduleType === "interval" ? { type: "interval", minutes: Number(minutes) || 60 }
      : scheduleType === "daily" ? { type: "daily", hour: Number(hour) || 0, minute: Number(minute) || 0 }
      : { type: "weekly", weekday: Number(weekday) || 0, hour: Number(hour) || 0, minute: Number(minute) || 0 };
    setBusy(true);
    try {
      await api("/api/scheduler", { method: "POST", json: { name: name.trim(), kind, schedule, params: parsed, enabled: false } });
      app.toast("Scheduled job created (disabled — enable it explicitly)", "ok");
      setOpen(false);
      setName("");
      await load();
    } catch (e: any) {
      app.toast(e.message, "error");
    } finally {
      setBusy(false);
    }
  };

  const toggle = async (job: any) => {
    try {
      await api(`/api/scheduler/${job.id}?enabled=${!job.enabled}`, { method: "PATCH" });
      app.toast(job.enabled ? "Job disabled" : "Job enabled", "ok");
      load();
    } catch (e: any) {
      app.toast(e.message, "error");
    }
  };

  const remove = async (job: any) => {
    if (!confirm(`Delete scheduled job "${job.name}"?`)) return;
    try {
      await api(`/api/scheduler/${job.id}`, { method: "DELETE" });
      app.toast("Job deleted", "ok");
      load();
    } catch (e: any) {
      app.toast(e.message, "error");
    }
  };

  const describeSchedule = (s: any) => {
    if (!s) return "—";
    if (s.type === "interval") return `every ${s.minutes} min`;
    if (s.type === "daily") return `daily at ${String(s.hour ?? 9).padStart(2, "0")}:${String(s.minute ?? 0).padStart(2, "0")}`;
    if (s.type === "weekly") return `weekly (day ${s.weekday ?? 0}) at ${String(s.hour ?? 0).padStart(2, "0")}:${String(s.minute ?? 0).padStart(2, "0")}`;
    return JSON.stringify(s);
  };

  const kindMeta = (k: string) => KINDS.find((x) => x.id === k);

  return (
    <>
      <div className="topbar">
        <div>
          <div className="topbar-title">Automation</div>
          <div className="topbar-sub">Scheduled scans &amp; reports · disabled by default · enable the scheduler in Settings</div>
        </div>
        <div className="row gap-8">
          <button className="btn" onClick={load}><RefreshCw size={13} /> Refresh</button>
          <button className="btn btn-primary" onClick={() => setOpen(true)}><Plus size={13} /> New scheduled job</button>
        </div>
      </div>

      <div className="workspace">
        <div className="workspace-pad">
          <div className="card" style={{ marginBottom: 18, borderColor: "color-mix(in srgb, var(--warn) 35%, var(--border))" }}>
            <div className="row gap-8">
              <AlertCircle size={14} style={{ color: "var(--warn)" }} />
              <span className="small muted">
                The in-process scheduler only runs while LOOP is serving and <b>scheduler_enabled</b> is on (Settings → Behavior).
                Jobs you create here start disabled — flip the power switch to opt in.
              </span>
            </div>
          </div>

          {loading ? (
            <div className="row gap-8 muted small"><span className="spinner" /> Loading…</div>
          ) : jobs.length === 0 ? (
            <div className="empty-state">
              <div className="empty-icon"><Clock size={20} /></div>
              <div className="strong" style={{ color: "var(--text)" }}>No scheduled jobs</div>
              <div className="small mt-8">Schedule recurring security scans or report snapshots.</div>
              <button className="btn btn-primary mt-16" onClick={() => setOpen(true)}><Plus size={13} /> Create job</button>
            </div>
          ) : (
            <div style={{ display: "flex", flexDirection: "column", gap: 10 }}>
              {jobs.map((j) => (
                <div key={j.id} className="card">
                  <div className="row-between wrap gap-8">
                    <div className="row gap-8" style={{ minWidth: 0 }}>
                      <div className="empty-icon" style={{ width: 36, height: 36, borderRadius: 14, margin: 0, color: j.enabled ? "var(--ink)" : "var(--faint)" }}>
                        {kindMeta(j.kind)?.icon ?? <Clock size={15} />}
                      </div>
                      <div style={{ minWidth: 0 }}>
                        <div className="strong" style={{ fontSize: 13.5 }}>{j.name}</div>
                        <div className="tiny faint">
                          <span className="mono">{j.kind}</span> · {describeSchedule(j.schedule)}
                          {j.params?.path && <> · <span className="mono">{j.params.path}</span></>}
                        </div>
                      </div>
                    </div>
                    <div className="row gap-4">
                      <span className={`badge tiny ${j.enabled ? "badge-ok" : ""}`}>{j.enabled ? "enabled" : "disabled"}</span>
                      <button className={`btn btn-sm ${j.enabled ? "" : "btn-primary"}`} onClick={() => toggle(j)}>
                        {j.enabled ? <PowerOff size={12} /> : <Power size={12} />} {j.enabled ? "Disable" : "Enable"}
                      </button>
                      <button type="button" className="icon-btn icon-btn-sm" style={{ color: "var(--error)" }} aria-label={`Delete scheduled job ${j.name}`} title="Delete scheduled job" onClick={() => remove(j)}><Trash2 size={14} /></button>
                    </div>
                  </div>
                  <div className="row wrap gap-12 mt-12 tiny">
                    <span className="faint">Last run: <span className="muted">{j.last_run ? relTime(j.last_run) : "never"}</span></span>
                    <span className="faint">Next run: <span className="muted">{j.enabled && j.next_run ? new Date(j.next_run.endsWith("Z") || j.next_run.includes("+") ? j.next_run : j.next_run + "Z").toLocaleString() : "—"}</span></span>
                    {j.last_error ? (
                      <span style={{ color: "var(--danger)" }}><AlertCircle size={10} /> {j.last_error}</span>
                    ) : j.last_run ? (
                      <span style={{ color: "var(--ok)" }}><CheckCircle2 size={10} /> ok</span>
                    ) : null}
                  </div>
                </div>
              ))}
            </div>
          )}
        </div>
      </div>

      {open && (
        <div className="modal-backdrop" onClick={() => setOpen(false)}>
          <div className="modal" style={{ maxWidth: 580 }} onClick={(e) => e.stopPropagation()}>
            <div className="modal-title">
              <span className="row gap-8"><CalendarClock size={18} /> New scheduled job</span>
              <button type="button" className="icon-btn icon-btn-sm" aria-label="Close scheduled job dialog" onClick={() => setOpen(false)}><X size={16} /></button>
            </div>
            <div className="field">
              <label className="field-label">Name</label>
              <input className="input" value={name} onChange={(e) => setName(e.target.value)} placeholder="Nightly Downloads scan" />
            </div>
            <div className="grid grid-2">
              <div className="field">
                <label className="field-label">Job type</label>
                <select className="select" value={kind} onChange={(e) => setKind(e.target.value)}>
                  {KINDS.map((k) => <option key={k.id} value={k.id}>{k.label}</option>)}
                </select>
              </div>
              <div className="field">
                <label className="field-label">Schedule</label>
                <select className="select" value={scheduleType} onChange={(e) => setScheduleType(e.target.value)}>
                  {SCHED_TYPES.map((s) => <option key={s.id} value={s.id}>{s.label}</option>)}
                </select>
              </div>
            </div>

            {scheduleType === "interval" ? (
              <div className="field">
                <label className="field-label">Every (minutes)</label>
                <input className="input" type="number" min={1} value={minutes} onChange={(e) => setMinutes(Number(e.target.value))} />
              </div>
            ) : (
              <div className="grid grid-2">
                <div className="field">
                  <label className="field-label">Hour (UTC, 0–23)</label>
                  <input className="input" type="number" min={0} max={23} value={hour} onChange={(e) => setHour(Number(e.target.value))} />
                </div>
                <div className="field">
                  <label className="field-label">Minute</label>
                  <input className="input" type="number" min={0} max={59} value={minute} onChange={(e) => setMinute(Number(e.target.value))} />
                </div>
                {scheduleType === "weekly" && (
                  <div className="field">
                    <label className="field-label">Weekday (0=Mon … 6=Sun)</label>
                    <input className="input" type="number" min={0} max={6} value={weekday} onChange={(e) => setWeekday(Number(e.target.value))} />
                  </div>
                )}
              </div>
            )}

            <div className="field">
              <label className="field-label">Params (JSON)</label>
              <textarea className="textarea mono" rows={4} value={params} onChange={(e) => setParams(e.target.value)} />
              <div className="tiny faint" style={{ marginTop: 3 }}>
                <Timer size={10} /> {kindMeta(kind)?.paramsHint}
              </div>
            </div>

            <div className="row gap-8">
              <button className="btn btn-primary" onClick={create} disabled={busy}>{busy ? <span className="spinner" /> : <Plus size={13} />} Create job</button>
              <button className="btn" onClick={() => setOpen(false)}>Cancel</button>
            </div>
          </div>
        </div>
      )}
    </>
  );
}
