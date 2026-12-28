"use client";

import React, { useCallback, useEffect, useState } from "react";
import {
  Activity, Bell, CheckCircle2, Clock, ListChecks, Loader2, MonitorSmartphone,
  Play, RefreshCw, Square, Trash2, UserRound, Workflow, XCircle, Pause, Save, Code2,
} from "lucide-react";
import { api, relTime } from "@/lib/api";
import { useApp } from "@/lib/store";

type Tab = "tasks" | "recorder" | "workflows" | "profiles" | "macros" | "notifications";

const STATUS_COLOR: Record<string, string> = {
  COMPLETED: "badge-ok", FAILED: "badge-danger", CANCELLED: "badge-danger",
  RUNNING: "badge-low", PAUSED: "badge-medium", WAITING_FOR_APPROVAL: "badge-medium",
  PLANNING: "badge-medium", PENDING: "badge-medium", VERIFYING: "badge-low",
};

function Status({ status }: { status: string }) {
  const Icon = status === "COMPLETED" ? CheckCircle2 : status === "FAILED" || status === "CANCELLED" ? XCircle : status === "PAUSED" ? Pause : Loader2;
  return (
    <span className={`badge tiny ${STATUS_COLOR[status] ?? ""}`}>
      <Icon size={9} className={status === "RUNNING" ? "spin" : ""} /> {status}
    </span>
  );
}

export default function OperatorPage() {
  const app = useApp();
  const [tab, setTab] = useState<Tab>("tasks");
  const [loading, setLoading] = useState(true);
  const [tasks, setTasks] = useState<any[]>([]);
  const [selected, setSelected] = useState<any>(null);
  const [recordings, setRecordings] = useState<any[]>([]);
  const [activeRec, setActiveRec] = useState<any>(null);
  const [recName, setRecName] = useState("My workflow");
  const [script, setScript] = useState("");
  const [workflows, setWorkflows] = useState<any[]>([]);
  const [runs, setRuns] = useState<any[]>([]);
  const [profiles, setProfiles] = useState<any[]>([]);
  const [context, setContext] = useState<any>({ workspace: "", browser: "", urls: [] });
  const [profileName, setProfileName] = useState("");
  const [profileKind, setProfileKind] = useState("development");
  const [macros, setMacros] = useState<any[]>([]);
  const [notifications, setNotifications] = useState<any[]>([]);
  const [unread, setUnread] = useState(0);
  const [approved, setApproved] = useState(false);
  const [busy, setBusy] = useState("");

  const fail = (e: any) => app.toast(e?.message ?? String(e), "error");

  const load = useCallback(async () => {
    setLoading(true);
    try {
      const [t, r, w, p, c, m, n] = await Promise.all([
        api<any>("/api/operator/tasks?limit=50"),
        api<any>("/api/operator/recordings"),
        api<any[]>("/api/workflows"),
        api<any>("/api/operator/profiles"),
        api<any>("/api/operator/context"),
        api<any>("/api/operator/macros"),
        api<any>("/api/operator/notifications?limit=50"),
      ]);
      setTasks(t.tasks ?? []);
      setRecordings(r.recordings ?? []);
      setActiveRec(r.active ?? null);
      setWorkflows(w ?? []);
      setProfiles(p.profiles ?? []);
      setContext(c ?? { workspace: "", browser: "", urls: [] });
      setMacros(m.macros ?? []);
      setNotifications(n.notifications ?? []);
      setUnread(n.unread ?? 0);
    } catch (e: any) {
      fail(e);
    } finally {
      setLoading(false);
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  useEffect(() => { load(); }, [load]);

  const openTask = async (id: string) => {
    try { setSelected(await api<any>(`/api/operator/tasks/${id}`)); } catch (e: any) { fail(e); }
  };

  const taskAction = async (id: string, action: "pause" | "resume" | "stop") => {
    try {
      await api(`/api/operator/tasks/${id}/${action}`, { method: "POST" });
      await load();
      if (selected?.id === id) await openTask(id);
    } catch (e: any) { fail(e); }
  };

  const saveContext = async () => {
    try {
      const updated = await api<any>("/api/operator/context", {
        method: "PUT",
        json: {
          workspace: context.workspace || "",
          browser: context.browser || "",
          urls: (context.urls ?? []).filter(Boolean),
        },
      });
      setContext(updated);
      app.toast("Computer preferences saved", "ok");
    } catch (e: any) { fail(e); }
  };

  const recorderAction = async (action: "start" | "stop" | "save") => {
    setBusy(action);
    try {
      if (action === "start") {
        await api("/api/operator/recordings/start", { method: "POST", json: { name: recName || "Recording" } });
      } else if (action === "stop") {
        if (!activeRec) throw new Error("No active recording");
        await api(`/api/operator/recordings/${activeRec.id}/stop`, { method: "POST" });
      } else {
        const target = activeRec ?? recordings.find((r) => r.status === "stopped");
        if (!target) throw new Error("No recording to save");
        const flow = await api<any>(`/api/operator/recordings/${target.id}/save`, {
          method: "POST", json: { name: recName || target.name, tags: ["recorded"] },
        });
        app.toast(`Saved workflow "${flow.name}"`, "ok");
      }
      await load();
    } catch (e: any) { fail(e); } finally { setBusy(""); }
  };

  const replay = async (id: string) => {
    if (!approved) { app.toast("Tick the approval box first. Playback opens a real browser.", "error"); return; }
    setBusy("replay");
    try {
      const result = await api<any>(`/api/operator/recordings/${id}/replay`, { method: "POST", json: { approved: true } });
      app.toast(`Replay ${result?.result?.status ?? "finished"}`, result?.result?.status === "completed" ? "ok" : "error");
      await load();
    } catch (e: any) { fail(e); } finally { setBusy(""); }
  };

  const showScript = async (id: string) => {
    try { setScript((await api<any>(`/api/operator/recordings/${id}/script`)).script ?? ""); } catch (e: any) { fail(e); }
  };

  const runWorkflow = async (id: string) => {
    if (!approved) { app.toast("Tick the approval box first.", "error"); return; }
    try {
      const run = await api<any>(`/api/workflows/${id}/run?approved=true&trigger=gui`, { method: "POST" });
      app.toast(`Workflow run: ${run.status}`, run.status === "error" ? "error" : "ok");
      setRuns(await api<any[]>(`/api/workflows/runs?workflow_id=${id}`));
    } catch (e: any) { fail(e); }
  };

  const createProfile = async () => {
    if (!profileName.trim()) { app.toast("Profile name is required", "error"); return; }
    try {
      await api("/api/operator/profiles", { method: "POST", json: { name: profileName, kind: profileKind, workspace: context.workspace || "" } });
      setProfileName("");
      await load();
    } catch (e: any) { fail(e); }
  };

  const runMacro = async (id: string) => {
    if (!approved) { app.toast("Tick the approval box first.", "error"); return; }
    try {
      const result = await api<any>(`/api/operator/macros/${id}/run`, { method: "POST", json: { approved: true } });
      app.toast(`Macro: ${result?.task?.status ?? "finished"}`, result?.task?.status === "COMPLETED" ? "ok" : "error");
      await load();
    } catch (e: any) { fail(e); }
  };

  return (
    <>
      <div className="topbar">
        <div>
          <div className="topbar-title">Operator</div>
          <div className="topbar-sub">Tasks, recordings, profiles, macros and notifications — every action is real, approved and logged</div>
        </div>
        <div className="row gap-8">
          <label className="row gap-4 tiny muted" title="Required before replay, workflow or macro runs">
            <input type="checkbox" checked={approved} onChange={(e) => setApproved(e.target.checked)} /> I approve execution
          </label>
          <button className="btn" onClick={load} disabled={loading}><RefreshCw size={13} /> Refresh</button>
        </div>
      </div>

      <div className="workspace">
        <div className="workspace-pad">
          <div className="tabs">
            <button className={`tab ${tab === "tasks" ? "active" : ""}`} onClick={() => setTab("tasks")}><ListChecks size={12} /> Tasks ({tasks.length})</button>
            <button className={`tab ${tab === "recorder" ? "active" : ""}`} onClick={() => setTab("recorder")}><MonitorSmartphone size={12} /> Recorder</button>
            <button className={`tab ${tab === "workflows" ? "active" : ""}`} onClick={() => setTab("workflows")}><Workflow size={12} /> Workflows ({workflows.length})</button>
            <button className={`tab ${tab === "profiles" ? "active" : ""}`} onClick={() => setTab("profiles")}><UserRound size={12} /> Profiles</button>
            <button className={`tab ${tab === "macros" ? "active" : ""}`} onClick={() => setTab("macros")}><Activity size={12} /> Macros</button>
            <button className={`tab ${tab === "notifications" ? "active" : ""}`} onClick={() => setTab("notifications")}><Bell size={12} /> Notifications ({unread})</button>
          </div>

          {tab === "tasks" && (
            <div className="grid grid-2" style={{ gap: 14 }}>
              <div style={{ display: "flex", flexDirection: "column", gap: 8 }}>
                {tasks.length === 0 && <div className="empty-state"><div className="empty-icon"><Clock size={20} /></div><div className="muted">No operator tasks yet. Run a plan, macro or recorded workflow.</div></div>}
                {tasks.map((t) => (
                  <div key={t.id} className="card" style={{ padding: 12, cursor: "pointer" }} onClick={() => openTask(t.id)}>
                    <div className="row-between gap-8 wrap">
                      <span className="strong small truncate" style={{ maxWidth: 280 }}>{t.name}</span>
                      <Status status={t.status} />
                    </div>
                    <div className="tiny faint mt-8">{t.kind} · step {t.current_step}/{t.step_total} · retries {t.retries} · {relTime(t.created_at)}</div>
                    <div className="row gap-8 mt-8">
                      <button className="btn tiny" onClick={(e) => { e.stopPropagation(); taskAction(t.id, "pause"); }}>Pause</button>
                      <button className="btn tiny" onClick={(e) => { e.stopPropagation(); taskAction(t.id, "resume"); }}>Resume</button>
                      <button className="btn tiny" onClick={(e) => { e.stopPropagation(); taskAction(t.id, "stop"); }}><Square size={10} /> Stop</button>
                    </div>
                  </div>
                ))}
              </div>
              <div className="card" style={{ padding: 14 }}>
                {!selected ? <div className="muted small">Select a task to see its timeline.</div> : (
                  <>
                    <div className="row-between gap-8"><span className="strong">{selected.name}</span><Status status={selected.status} /></div>
                    <div className="tiny faint mt-8">{selected.id} · {selected.agent || "no agent"} · {selected.environment || "—"}</div>
                    {selected.error && <div className="tiny mt-8" style={{ color: "var(--danger)" }}>{selected.error}</div>}
                    <div className="mt-8" style={{ maxHeight: 420, overflow: "auto", display: "flex", flexDirection: "column", gap: 6 }}>
                      {(selected.events ?? []).map((e: any) => (
                        <div key={`${e.seq}-${e.at}`} className="tiny">
                          <span className="faint">{relTime(e.at)}</span> · <span className="badge tiny">{e.kind}</span>{e.status ? ` · ${e.status}` : ""} — {e.message}
                        </div>
                      ))}
                    </div>
                  </>
                )}
              </div>
            </div>
          )}

          {tab === "recorder" && (
            <div style={{ display: "flex", flexDirection: "column", gap: 12 }}>
              <div className="card" style={{ padding: 14 }}>
                <div className="row gap-8 wrap">
                  <input className="input" placeholder="Recording name" value={recName} onChange={(e) => setRecName(e.target.value)} style={{ maxWidth: 260 }} />
                  <button className="btn" onClick={() => recorderAction("start")} disabled={busy !== "" || !!activeRec}><Play size={12} /> Start</button>
                  <button className="btn" onClick={() => recorderAction("stop")} disabled={busy !== "" || !activeRec}><Square size={12} /> Stop</button>
                  <button className="btn" onClick={() => recorderAction("save")} disabled={busy !== ""}><Save size={12} /> Save as workflow</button>
                  {activeRec && <span className="badge tiny badge-medium">recording · {activeRec.event_count} event(s)</span>}
                </div>
                <div className="tiny faint mt-8">
                  The recorder captures browser events from pages LOOP opens and events posted by integrations. Password, token, OTP and card fields are stored as [redacted] and are never replayed.
                </div>
              </div>
              {recordings.map((r) => (
                <div key={r.id} className="card" style={{ padding: 12 }}>
                  <div className="row-between gap-8 wrap">
                    <span className="strong small">{r.name}</span>
                    <span className="badge tiny">{r.status}</span>
                  </div>
                  <div className="tiny faint mt-8">{r.event_count} event(s) · {r.redacted} redacted · {relTime(r.created_at)}</div>
                  <div className="row gap-8 mt-8">
                    <button className="btn tiny" onClick={() => replay(r.id)} disabled={!approved}><Play size={10} /> Replay</button>
                    <button className="btn tiny" onClick={() => showScript(r.id)}><Code2 size={10} /> Script</button>
                  </div>
                </div>
              ))}
              {script && (
                <div className="card" style={{ padding: 12 }}>
                  <div className="row-between"><span className="small strong">Generated Playwright script</span><button className="btn tiny" onClick={() => setScript("")}>Close</button></div>
                  <pre className="code mt-8" style={{ fontSize: 11, maxHeight: 320, overflow: "auto" }}>{script}</pre>
                </div>
              )}
            </div>
          )}

          {tab === "workflows" && (
            <div className="grid grid-2" style={{ gap: 14 }}>
              <div style={{ display: "flex", flexDirection: "column", gap: 8 }}>
                {workflows.length === 0 && <div className="empty-state"><div className="muted">No workflows. Save a recording to create one.</div></div>}
                {workflows.map((w) => (
                  <div key={w.id} className="card" style={{ padding: 12 }}>
                    <div className="row-between gap-8"><span className="strong small">{w.name}</span><span className="badge tiny">{w.steps.length} step(s)</span></div>
                    <div className="tiny faint mt-8">{w.trigger?.type ?? "manual"} · {(w.trigger?.tags ?? []).join(", ") || "no tags"}</div>
                    <div className="row gap-8 mt-8">
                      <button className="btn tiny" onClick={() => runWorkflow(w.id)} disabled={!approved}><Play size={10} /> Run</button>
                      <button className="btn tiny" onClick={async () => { try { setRuns(await api<any[]>(`/api/workflows/runs?workflow_id=${w.id}`)); } catch (e: any) { fail(e); } }}>Runs</button>
                    </div>
                  </div>
                ))}
              </div>
              <div className="card" style={{ padding: 14 }}>
                <div className="strong small">Run history</div>
                {runs.length === 0 ? <div className="muted tiny mt-8">Choose a workflow and open its runs.</div> : runs.map((r) => (
                  <div key={r.id} className="tiny mt-8"><span className="badge tiny">{r.status}</span> {relTime(r.started_at)} · {r.log?.length ?? 0} step log(s) {r.error ? `· ${r.error}` : ""}</div>
                ))}
              </div>
            </div>
          )}

          {tab === "profiles" && (
            <div className="grid grid-2" style={{ gap: 14 }}>
              <div className="card" style={{ padding: 14 }}>
                <div className="strong small">New profile</div>
                <input className="input mt-8" placeholder="Name (e.g. Development)" value={profileName} onChange={(e) => setProfileName(e.target.value)} />
                <select className="input mt-8" value={profileKind} onChange={(e) => setProfileKind(e.target.value)}>
                  <option value="development">development</option>
                  <option value="research">research</option>
                  <option value="testing">testing</option>
                  <option value="custom">custom</option>
                </select>
                <button className="btn mt-8" onClick={createProfile}>Create profile</button>
                <div className="divider" style={{ margin: "14px 0" }} />
                <div className="strong small">Preferences</div>
                <input className="input mt-8" placeholder="Workspace folder" value={context.workspace ?? ""} onChange={(e) => setContext({ ...context, workspace: e.target.value })} />
                <input className="input mt-8" placeholder="Preferred browser" value={context.browser ?? ""} onChange={(e) => setContext({ ...context, browser: e.target.value })} />
                <input className="input mt-8" placeholder="Approved URL(s), comma separated" value={(context.urls ?? []).join(", ")} onChange={(e) => setContext({ ...context, urls: e.target.value.split(",").map((s) => s.trim()).filter(Boolean) })} />
                <button className="btn mt-8" onClick={saveContext}><Save size={12} /> Save preferences</button>
              </div>
              <div style={{ display: "flex", flexDirection: "column", gap: 8 }}>
                {profiles.length === 0 && <div className="empty-state"><div className="muted">No saved computer profiles.</div></div>}
                {profiles.map((p) => (
                  <div key={p.id} className="card" style={{ padding: 12 }}>
                    <div className="row-between gap-8"><span className="strong small">{p.name}</span><span className="badge tiny">{p.kind}</span></div>
                    <div className="tiny faint mt-8">{p.workspace || "no workspace"} · {p.apps?.length ?? 0} app(s) · {p.urls?.length ?? 0} URL(s)</div>
                    <div className="row gap-8 mt-8">
                      <button className="btn tiny" onClick={async () => { try { await api(`/api/operator/profiles/${p.id}/activate`, { method: "POST" }); app.toast("Profile loaded. Nothing was opened.", "ok"); await load(); } catch (e: any) { fail(e); } }}>Activate</button>
                      <button className="btn tiny" onClick={async () => { try { await api(`/api/operator/profiles/${p.id}`, { method: "DELETE" }); await load(); } catch (e: any) { fail(e); } }}><Trash2 size={10} /> Delete</button>
                    </div>
                  </div>
                ))}
              </div>
            </div>
          )}

          {tab === "macros" && (
            <div style={{ display: "flex", flexDirection: "column", gap: 8 }}>
              {macros.length === 0 && <div className="empty-state"><div className="muted">No macros. Create one with the CLI: <code>/macro create {"{...}"}</code></div></div>}
              {macros.map((m) => (
                <div key={m.id} className="card" style={{ padding: 12 }}>
                  <div className="row-between gap-8"><span className="strong small">{m.name}</span><span className="badge tiny">{m.steps.length} step(s)</span></div>
                  <div className="tiny faint mt-8">{m.description || "No description"} · inputs: {(m.inputs ?? []).join(", ") || "none"}</div>
                  <button className="btn tiny mt-8" onClick={() => runMacro(m.id)} disabled={!approved}><Play size={10} /> Run</button>
                </div>
              ))}
            </div>
          )}

          {tab === "notifications" && (
            <div style={{ display: "flex", flexDirection: "column", gap: 8 }}>
              <div className="row gap-8">
                <button className="btn tiny" onClick={async () => { try { await api("/api/operator/notifications/read", { method: "POST" }); await load(); } catch (e: any) { fail(e); } }}>Mark all read</button>
                <button className="btn tiny" onClick={async () => { try { await api("/api/operator/notifications", { method: "DELETE" }); await load(); } catch (e: any) { fail(e); } }}><Trash2 size={10} /> Clear</button>
                <span className="tiny muted">External delivery is not configured.</span>
              </div>
              {notifications.length === 0 && <div className="empty-state"><div className="muted">No notifications.</div></div>}
              {notifications.map((n) => (
                <div key={n.id} className="card" style={{ padding: 12 }}>
                  <div className="row-between gap-8"><span className="small strong">{n.read ? "✓" : "•"} {n.title}</span><span className={`badge tiny ${n.level === "error" ? "badge-danger" : n.level === "ok" ? "badge-ok" : "badge-medium"}`}>{n.level}</span></div>
                  <div className="tiny faint mt-8">{n.body} · {relTime(n.created_at)}</div>
                </div>
              ))}
            </div>
          )}
        </div>
      </div>
    </>
  );
}
