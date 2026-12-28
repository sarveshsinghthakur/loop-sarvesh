"use client";

import React, { useCallback, useEffect, useState } from "react";
import { Workflow, Plus, Play, RefreshCw, Trash2, CheckCircle2, ShieldAlert, Clock } from "lucide-react";
import { api, relTime } from "@/lib/api";
import { useApp } from "@/lib/store";

const SAMPLE = JSON.stringify([
  { type: "agent", agent: "research", prompt: "Analyze the project folder changes and summarize progress" },
  { type: "approval", message: "Send the weekly summary?" },
  { type: "agent", agent: "email", prompt: "Write an email draft with the progress report" },
  { type: "output", label: "summary" },
], null, 2);

const STEP_TYPES = ["agent", "scan", "connector", "condition", "approval", "output"];

export default function WorkflowsPage() {
  const app = useApp();
  const [flows, setFlows] = useState<any[]>([]);
  const [runs, setRuns] = useState<any[]>([]);
  const [name, setName] = useState("");
  const [description, setDescription] = useState("");
  const [steps, setSteps] = useState(SAMPLE);
  const [triggerType, setTriggerType] = useState("manual");
  const [minutes, setMinutes] = useState(60);
  const [hour, setHour] = useState(9);
  const [busy, setBusy] = useState(false);
  const [openRun, setOpenRun] = useState<any>(null);

  const load = useCallback(async () => {
    try {
      const [f, r] = await Promise.all([api<any[]>("/api/workflows"), api<any[]>("/api/workflows/runs?limit=20")]);
      setFlows(f);
      setRuns(r);
    } catch (e: any) {
      app.toast(e.message, "error");
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  useEffect(() => { load(); }, [load]);

  const create = async () => {
    let parsed: any;
    try {
      parsed = JSON.parse(steps);
    } catch {
      return app.toast("Steps must be valid JSON", "error");
    }
    const trigger = triggerType === "schedule"
      ? { type: "schedule", schedule: triggerType === "schedule" && minutes > 0 && minutes < 60 ? { type: "interval", minutes } : { type: "daily", hour, minute: 0 } }
      : { type: "manual" };
    setBusy(true);
    try {
      await api("/api/workflows", { method: "POST", json: { name: name || "Untitled workflow", description, steps: parsed, trigger } });
      setName(""); setDescription("");
      await load();
      app.toast("Workflow created", "ok");
    } catch (e: any) {
      app.toast(e.message, "error");
    } finally {
      setBusy(false);
    }
  };

  const run = async (flow: any, approved: boolean) => {
    if (!confirm(`Run "${flow.name}"${approved ? " with approval for sensitive steps" : ""}?`)) return;
    try {
      const result = await api<any>(`/api/workflows/${flow.id}/run?approved=${approved}`, { method: "POST" });
      setOpenRun(result);
      await load();
      app.toast(`Run ${result.status}`, result.status === "error" ? "error" : "ok");
    } catch (e: any) {
      app.toast(e.message, "error");
    }
  };

  const resume = async (r: any) => {
    try {
      const result = await api<any>(`/api/workflows/runs/${r.id}/resume?approved=true`, { method: "POST" });
      setOpenRun(result);
      await load();
    } catch (e: any) {
      app.toast(e.message, "error");
    }
  };

  const remove = async (flow: any) => {
    if (!confirm(`Delete workflow "${flow.name}"?`)) return;
    try {
      await api(`/api/workflows/${flow.id}`, { method: "DELETE" });
      await load();
    } catch (e: any) {
      app.toast(e.message, "error");
    }
  };

  return (
    <>
      <div className="topbar">
        <div>
          <div className="topbar-title">Workflows</div>
          <div className="topbar-sub">Chain agents, scans, connectors and approval steps · run manually or on a schedule</div>
        </div>
        <button className="btn" onClick={load}><RefreshCw size={13} /> Refresh</button>
      </div>
      <div className="workspace">
        <div className="workspace-pad">
          <div className="grid grid-2" style={{ alignItems: "start" }}>
            <div style={{ display: "flex", flexDirection: "column", gap: 10 }}>
              {flows.length === 0 ? (
                <div className="empty-state"><div className="empty-icon"><Workflow size={20} /></div><div className="muted">No workflows yet.</div></div>
              ) : flows.map((flow) => (
                <div key={flow.id} className="card">
                  <div className="row-between wrap gap-8">
                    <div style={{ minWidth: 0 }}>
                      <div className="strong small truncate">{flow.name}</div>
                      <div className="tiny faint">{flow.steps.length} steps · trigger {flow.trigger?.type ?? "manual"} · {flow.description || "no description"}</div>
                    </div>
                    <div className="row gap-4">
                      <button className="btn btn-sm" onClick={() => run(flow, false)}><Play size={11} /> Run</button>
                      <button className="btn btn-sm" onClick={() => run(flow, true)}><CheckCircle2 size={11} /> Run approved</button>
                      <button className="icon-btn icon-btn-sm" style={{ color: "var(--danger)" }} onClick={() => remove(flow)} aria-label="Delete workflow"><Trash2 size={12} /></button>
                    </div>
                  </div>
                  <div className="row wrap gap-4 mt-8">
                    {flow.steps.map((s: any, i: number) => (
                      <span key={i} className="badge tiny mono">{i + 1}. {s.type}</span>
                    ))}
                  </div>
                </div>
              ))}

              <div className="row gap-8" style={{ marginTop: 14 }}><Clock size={14} /> <span className="strong small">Recent runs</span></div>
              {runs.map((r) => (
                <div key={r.id} className="card" style={{ padding: 11 }}>
                  <div className="row-between gap-8">
                    <div className="row gap-8">
                      <span className={`badge tiny ${r.status === "done" ? "badge-ok" : r.status === "error" ? "badge-danger" : "badge-medium"}`}>{r.status}</span>
                      <span className="tiny muted">{relTime(r.started_at)} · {r.trigger} · {r.log.length} steps</span>
                    </div>
                    <div className="row gap-4">
                      <button className="btn btn-sm" onClick={() => setOpenRun(r)}>Log</button>
                      {r.status === "awaiting_approval" && <button className="btn btn-sm" onClick={() => resume(r)}>Approve</button>}
                    </div>
                  </div>
                  {r.error && <div className="tiny mt-8" style={{ color: "var(--danger)" }}>{r.error}</div>}
                </div>
              ))}
            </div>

            <div className="card">
              <div className="strong small" style={{ marginBottom: 10 }}><Plus size={13} /> New workflow</div>
              <div className="field">
                <label className="field-label">Name</label>
                <input className="input" value={name} onChange={(e) => setName(e.target.value)} placeholder="Weekly project progress" />
              </div>
              <div className="field">
                <label className="field-label">Description</label>
                <input className="input" value={description} onChange={(e) => setDescription(e.target.value)} />
              </div>
              <div className="field">
                <label className="field-label">Trigger</label>
                <select className="select" value={triggerType} onChange={(e) => setTriggerType(e.target.value)}>
                  <option value="manual">Manual</option>
                  <option value="schedule">Schedule</option>
                </select>
              </div>
              {triggerType === "schedule" && (
                <div className="grid grid-2">
                  <div className="field">
                    <label className="field-label">Every N minutes (0 = daily)</label>
                    <input className="input" type="number" min={0} value={minutes} onChange={(e) => setMinutes(Number(e.target.value))} />
                  </div>
                  <div className="field">
                    <label className="field-label">Daily hour (UTC)</label>
                    <input className="input" type="number" min={0} max={23} value={hour} onChange={(e) => setHour(Number(e.target.value))} />
                  </div>
                </div>
              )}
              <div className="field">
                <label className="field-label">Steps (JSON) — types: {STEP_TYPES.join(", ")}</label>
                <textarea className="textarea mono" rows={12} value={steps} onChange={(e) => setSteps(e.target.value)} style={{ fontSize: 11 }} />
              </div>
              <div className="tiny faint" style={{ marginBottom: 8 }}>
                <ShieldAlert size={10} /> Connector steps and approval steps stop until approved.
              </div>
              <button className="btn btn-primary" onClick={create} disabled={busy}>{busy ? <span className="spinner" /> : <Plus size={13} />} Create workflow</button>
            </div>
          </div>

          {openRun && (
            <div className="modal-backdrop" onClick={() => setOpenRun(null)}>
              <div className="modal" style={{ maxWidth: 760 }} onClick={(e) => e.stopPropagation()}>
                <div className="modal-title">
                  <span>Run {openRun.id.slice(0, 8)} · {openRun.status}</span>
                  <button className="icon-btn icon-btn-sm" onClick={() => setOpenRun(null)}>×</button>
                </div>
                {openRun.log.map((entry: any, i: number) => (
                  <div key={i} className="card" style={{ marginBottom: 8, padding: 10 }}>
                    <div className="row gap-8">
                      <span className={`badge tiny ${entry.status === "done" || entry.status === "approved" ? "badge-ok" : entry.status === "error" ? "badge-danger" : ""}`}>{entry.status}</span>
                      <span className="tiny mono">step {entry.index + 1} · {entry.type}</span>
                    </div>
                    {entry.output && <pre className="code mt-8" style={{ fontSize: 10.5, maxHeight: 200 }}>{entry.output}</pre>}
                    {entry.error && <div className="tiny mt-8" style={{ color: "var(--danger)" }}>{entry.error}</div>}
                    {entry.message && <div className="tiny mt-8">{entry.message}</div>}
                  </div>
                ))}
                {openRun.error && <div className="small" style={{ color: "var(--danger)" }}>{openRun.error}</div>}
              </div>
            </div>
          )}
        </div>
      </div>
    </>
  );
}
