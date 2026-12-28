"use client";

import React, { useCallback, useEffect, useState } from "react";
import {
  MonitorSmartphone, Power, Play, ShieldAlert, OctagonX, ListChecks, Globe,
  MousePointerClick, Camera, Type, Navigation, Clock, CheckCircle2, XCircle,
  RefreshCw, Lock, Unlock, Info,
} from "lucide-react";
import { api, getToken, relTime } from "@/lib/api";
import { useApp } from "@/lib/store";

const ACTION_ICON: Record<string, React.ReactNode> = {
  navigate: <Navigation size={12} />,
  click: <MousePointerClick size={12} />,
  type: <Type size={12} />,
  screenshot: <Camera size={12} />,
  wait: <Clock size={12} />,
  scroll: <ListChecks size={12} />,
};

export default function ComputerPage() {
  const app = useApp();
  const [activity, setActivity] = useState<any[]>([]);
  const [available, setAvailable] = useState<boolean>(false);
  const [reason, setReason] = useState("");
  const [allowlist, setAllowlist] = useState("");
  const [enabled, setEnabled] = useState(false);
  const [instruction, setInstruction] = useState("");
  const [plan, setPlan] = useState<any[] | null>(null);
  const [results, setResults] = useState<any[] | null>(null);
  const [busy, setBusy] = useState(false);
  const [sessionId, setSessionId] = useState<string | null>(null);
  const [session, setSession] = useState<any | null>(null);
  const [approved, setApproved] = useState(false);
  const [liveFrame, setLiveFrame] = useState<string | null>(null);
  const [emergency, setEmergency] = useState(false);
  const [local, setLocal] = useState<any>(null);
  const [localApps, setLocalApps] = useState("");
  const [localUrls, setLocalUrls] = useState("");
  const [localFolders, setLocalFolders] = useState("");
  const [localShot, setLocalShot] = useState<string | null>(null);
  const [localWindows, setLocalWindows] = useState<any[] | null>(null);
  const [openTarget, setOpenTarget] = useState("");

  const loadLocal = useCallback(async () => {
    try {
      const res = await api<any>("/api/computer/local");
      setLocal(res);
      const p = res.permissions ?? {};
      setLocalApps((prev) => prev || (p.apps ?? []).join("\n"));
      setLocalUrls((prev) => prev || (p.urls ?? []).join("\n"));
      setLocalFolders((prev) => prev || (p.folders ?? []).join("\n"));
    } catch (e: any) {
      app.toast(e.message, "error");
    }
  }, [app]);

  const splitList = (value: string) => value.split(/[\n,]/).map((s) => s.trim()).filter(Boolean);

  const saveLocal = async (extra: Record<string, unknown> = {}) => {
    setBusy(true);
    try {
      await api("/api/computer/local/permissions", {
        method: "PUT",
        json: {
          enabled: true,
          apps: splitList(localApps),
          urls: splitList(localUrls),
          folders: splitList(localFolders),
          ...extra,
        },
      });
      app.toast("Local computer permissions saved", "ok");
      loadLocal();
    } catch (e: any) {
      app.toast(e.message, "error");
    } finally {
      setBusy(false);
    }
  };

  const doLocalScreenshot = async () => {
    setBusy(true);
    try {
      const res = await api<any>("/api/computer/local/screenshot", { method: "POST" });
      const token = await getToken();
      const file = await fetch(`/api/computer/local/screenshot/file?path=${encodeURIComponent(res.path)}`, {
        headers: { "X-LOOP-Token": token },
      });
      if (!file.ok) throw new Error("Screenshot could not be loaded");
      setLocalShot(URL.createObjectURL(await file.blob()));
      app.toast(`Screenshot captured (${res.backend})`, "ok");
    } catch (e: any) {
      app.toast(e.message, "error");
    } finally {
      setBusy(false);
    }
  };

  const doListWindows = async () => {
    setBusy(true);
    try {
      const res = await api<any>("/api/computer/local/windows");
      setLocalWindows(res.windows ?? []);
    } catch (e: any) {
      app.toast(e.message, "error");
    } finally {
      setBusy(false);
    }
  };

  const doOpenTarget = async () => {
    if (!openTarget.trim()) return app.toast("Enter an allowlisted URL or application", "error");
    setBusy(true);
    try {
      await api("/api/computer/local/open", { method: "POST", json: { target: openTarget.trim(), approved: true } });
      app.toast(`Opened ${openTarget.trim()}`, "ok");
    } catch (e: any) {
      app.toast(e.message, "error");
    } finally {
      setBusy(false);
    }
  };

  const load = useCallback(async () => {
    try {
      const res = await api<any>("/api/computer/activity");
      setActivity(res.activity ?? []);
      setAvailable(res.available);
      setReason(res.reason ?? "");
      setEnabled(Boolean(res.enabled));
      setEmergency(Boolean(res.emergency_stop));
      if (Array.isArray(res.allowlist)) setAllowlist((prev) => prev || res.allowlist.join("\n"));
    } catch (e: any) {
      app.toast(e.message, "error");
    }
  }, [app]);

  useEffect(() => {
    load();
  }, [load]);

  useEffect(() => {
    loadLocal();
  }, [loadLocal]);

  const doEnable = async () => {
    const items = allowlist.split(/[\n,]/).map((s) => s.trim()).filter(Boolean);
    setBusy(true);
    try {
      await api("/api/computer/enable", { method: "POST", json: { allowlist: items } });
      setEnabled(true);
      setEmergency(false);
      app.toast("Computer-use enabled", "ok");
      load();
    } catch (e: any) {
      app.toast(e.message, "error");
    } finally {
      setBusy(false);
    }
  };

  const doDisable = async () => {
    try {
      await api("/api/computer/disable", { method: "POST" });
      setEnabled(false);
      app.toast("Computer-use disabled", "ok");
      load();
    } catch (e: any) {
      app.toast(e.message, "error");
    }
  };

  const doEmergencyStop = async () => {
    try {
      await api("/api/computer/emergency-stop", { method: "POST" });
      setEmergency(true);
      setEnabled(false);
      setPlan(null);
      app.toast("EMERGENCY STOP — computer-use halted", "error");
      load();
    } catch (e: any) {
      app.toast(e.message, "error");
    }
  };

  const doPlan = async () => {
    if (!instruction.trim()) return app.toast("Describe the task to plan", "error");
    setBusy(true);
    setResults(null);
    try {
      const res = await api<any>("/api/computer/plan", { method: "POST", json: { instruction } });
      setPlan(res.actions ?? []);
    } catch (e: any) {
      app.toast(e.message, "error");
    } finally {
      setBusy(false);
    }
  };

  const doExecute = async (approved: boolean) => {
    if (!plan?.length) return;
    setBusy(true);
    try {
      const res = await api<any>("/api/computer/execute", { method: "POST", json: { actions: plan, approved } });
      setResults(res.results ?? []);
      const allOk = (res.results ?? []).every((r: any) => r.ok);
      app.toast(allOk ? "Actions executed" : "Some actions failed — see results", allOk ? "ok" : "error");
      if (allOk) setPlan(null);
      load();
    } catch (e: any) {
      if (e.status === 202) app.toast("Some actions require explicit approval", "info");
      else app.toast(e.message, "error");
    } finally {
      setBusy(false);
    }
  };

  const runTask = async () => {
    if (!instruction.trim()) return app.toast("Describe the task to run", "error");
    setBusy(true);
    setResults(null);
    setSession(null);
    setLiveFrame(null);
    try {
      const res = await api<any>("/api/computer/run", { method: "POST", json: { instruction, approved } });
      setSessionId(res.session?.id ?? null);
      setSession(res.session ?? null);
      setResults(res.report?.results ?? []);
      app.toast(res.report?.message ?? "Task finished", res.report?.status === "COMPLETED" ? "ok" : "info");
      load();
    } catch (e: any) {
      app.toast(e.message, "error");
    } finally {
      setBusy(false);
    }
  };

  useEffect(() => {
    if (!sessionId) return;
    const timer = setInterval(async () => {
      try {
        const res = await api<any>(`/api/computer/sessions/${sessionId}`);
        setSession(res.session);
        const token = await getToken();
        const frameRes = await fetch(`/api/computer/sessions/${sessionId}/frame`, { headers: { "X-LOOP-Token": token } });
        if (frameRes.ok) {
          const blob = await frameRes.blob();
          setLiveFrame((prev) => {
            if (prev) URL.revokeObjectURL(prev);
            return URL.createObjectURL(blob);
          });
        }
      } catch {
        // ignore polling errors
      }
    }, 1200);
    return () => clearInterval(timer);
  }, [sessionId]);

  const controlSession = async (action: "pause" | "resume" | "stop" | "takeover" | "return-control") => {
    if (!sessionId) return;
    try {
      await api(`/api/computer/sessions/${sessionId}/${action}`, { method: "POST" });
      const res = await api<any>(`/api/computer/sessions/${sessionId}`);
      setSession(res.session);
    } catch (e: any) {
      app.toast(e.message, "error");
    }
  };

  const sensitiveInPlan = (plan ?? []).some((a) => a.sensitive);

  return (
    <>
      <div className="topbar">
        <div>
          <div className="topbar-title">Computer Agent</div>
          <div className="topbar-sub">Browser automation via Playwright · disabled by default · allowlisted targets · approval gates · emergency stop</div>
        </div>
        <button className="btn" onClick={load}><RefreshCw size={13} /> Refresh</button>
      </div>

      <div className="workspace">
        <div className="workspace-pad">
          {!available && (
            <div className="card" style={{ marginBottom: 16, borderColor: "color-mix(in srgb, var(--warn) 45%, var(--border))" }}>
              <div className="row gap-8" style={{ marginBottom: 6 }}>
                <Info size={15} style={{ color: "var(--warn)" }} />
                <span className="strong">Playwright is not installed</span>
              </div>
              <div className="small muted" style={{ lineHeight: 1.6 }}>
                {reason || "The browser automation engine needs Playwright."} The computer-use interface, allowlist, approval gates and emergency stop are real;
                executions will return a clear &quot;not configured&quot; error until Playwright and Chromium are installed:
              </div>
              <pre className="code mt-8" style={{ fontSize: 11.5 }}>pip install playwright{`\n`}playwright install chromium</pre>
            </div>
          )}

          {/* Local computer */}
          <div className="card" style={{ marginBottom: 18 }}>
            <div className="row-between" style={{ marginBottom: 10 }}>
              <div className="row gap-8">
                <MonitorSmartphone size={17} />
                <span className="strong">Local computer</span>
              </div>
              <span className={`badge ${local?.permissions?.enabled ? "badge-ok" : ""}`}>
                {local?.permissions?.enabled ? "enabled" : "disabled"}
              </span>
            </div>
            <div className="tiny faint" style={{ marginBottom: 10, lineHeight: 1.6 }}>
              Screenshots and app launching on this computer. Backends: screen capture{" "}
              <span className="mono">{local?.capabilities?.screenshot || "not available"}</span>, windows{" "}
              <span className="mono">{local?.capabilities?.windows || "not available"}</span>. Screen capture stays off until you allow it.
            </div>
            <div className="grid grid-2" style={{ gap: 12 }}>
              <div className="field">
                <label className="field-label">Allowed apps (one per line)</label>
                <textarea className="textarea mono" rows={2} placeholder={"notepad\nC:\\Tools\\tool.exe"} value={localApps} onChange={(e) => setLocalApps(e.target.value)} />
              </div>
              <div className="field">
                <label className="field-label">Allowed URL domains / prefixes</label>
                <textarea className="textarea mono" rows={2} placeholder={"example.com\nhttps://docs.example.org"} value={localUrls} onChange={(e) => setLocalUrls(e.target.value)} />
              </div>
              <div className="field">
                <label className="field-label">Allowed folders</label>
                <textarea className="textarea mono" rows={2} placeholder="C:\\Users\\me\\Documents" value={localFolders} onChange={(e) => setLocalFolders(e.target.value)} />
              </div>
              <div className="field">
                <label className="field-label">Open an allowlisted target (needs approval here)</label>
                <div className="row gap-8">
                  <input className="input" style={{ flex: 1 }} placeholder="https://example.com or notepad" value={openTarget} onChange={(e) => setOpenTarget(e.target.value)} />
                  <button className="btn" onClick={doOpenTarget} disabled={busy}>Open</button>
                </div>
              </div>
            </div>
            <div className="row gap-8 wrap" style={{ marginTop: 10 }}>
              <button className="btn btn-primary" onClick={() => saveLocal()} disabled={busy}>
                {busy ? <span className="spinner" /> : <Power size={13} />} Save &amp; enable
              </button>
              <label className="row gap-8 small">
                <input
                  type="checkbox"
                  checked={Boolean(local?.permissions?.allow_screenshots)}
                  onChange={(e) => saveLocal({ allow_screenshots: e.target.checked })}
                />
                Allow screen capture
              </label>
              <button className="btn" onClick={doLocalScreenshot} disabled={busy || !local?.permissions?.allow_screenshots}>
                <Camera size={13} /> Capture screenshot
              </button>
              <button className="btn" onClick={doListWindows} disabled={busy}>
                <ListChecks size={13} /> List windows
              </button>
            </div>
            {localShot && (
              <div style={{ marginTop: 12 }}>
                <div className="tiny faint" style={{ marginBottom: 6 }}>Latest screenshot — this is the real screen, captured on request.</div>
                {/* eslint-disable-next-line @next/next/no-img-element */}
                <img src={localShot} alt="Desktop screenshot" style={{ width: "100%", borderRadius: 12, border: "1px solid var(--line)" }} />
              </div>
            )}
            {localWindows && (
              <div style={{ marginTop: 12 }}>
                {localWindows.length === 0 ? (
                  <div className="small muted">No visible windows.</div>
                ) : (
                  <table className="table">
                    <thead><tr><th>App</th><th>Title</th></tr></thead>
                    <tbody>
                      {localWindows.map((w, i) => (
                        <tr key={i}><td className="small strong">{w.app}</td><td className="small muted truncate">{w.title}</td></tr>
                      ))}
                    </tbody>
                  </table>
                )}
              </div>
            )}
          </div>

          {/* Control panel */}
          <div className="grid grid-2" style={{ marginBottom: 18 }}>
            <div className="card">
              <div className="row-between" style={{ marginBottom: 10 }}>
                <div className="row gap-8">
                  <MonitorSmartphone size={17} />
                  <span className="strong">Control</span>
                </div>
                <span className={`badge ${emergency ? "badge-danger" : enabled ? "badge-ok" : ""}`}>
                  {emergency ? "emergency stop" : enabled ? "enabled" : "disabled"}
                </span>
              </div>
              <div className="field">
                <label className="field-label">Allowed targets (domains or URL prefixes, comma or newline separated)</label>
                <textarea
                  className="textarea mono"
                  rows={3}
                  placeholder={"example.com\nhttps://docs.example.org\n* (any — not recommended)"}
                  value={allowlist}
                  onChange={(e) => setAllowlist(e.target.value)}
                />
                <div className="tiny faint" style={{ marginTop: 3 }}>Actions whose target is not on this list are rejected by the adapter before execution.</div>
              </div>
              <div className="row gap-8">
                <button className="btn btn-primary" onClick={doEnable} disabled={busy}><Power size={13} /> Enable</button>
                <button className="btn" onClick={doDisable}>Disable</button>
                <button className="btn btn-danger" onClick={doEmergencyStop} style={{ marginLeft: "auto" }}><OctagonX size={13} /> Emergency stop</button>
              </div>
              <div className="tiny faint" style={{ marginTop: 10 }}>
                Computer-use is server-side state for this process. Enabling it is required before any plan can execute.
              </div>
            </div>

            <div className="card">
              <div className="row gap-8" style={{ marginBottom: 10 }}>
                <Play size={17} />
                <span className="strong">Run a live task</span>
              </div>
              <div className="field">
                <label className="field-label">Instruction</label>
                <textarea
                  className="textarea"
                  rows={3}
                  placeholder="Open https://example.com and take a screenshot"
                  value={instruction}
                  onChange={(e) => setInstruction(e.target.value)}
                />
              </div>
              <label className="row gap-8" style={{ marginBottom: 10, cursor: "pointer" }}>
                <input type="checkbox" checked={approved} onChange={(e) => setApproved(e.target.checked)} />
                <span className="small">Approve sensitive actions in this run</span>
              </label>
              <div className="row gap-8">
                <button className="btn btn-primary" onClick={runTask} disabled={busy || !instruction.trim()}>
                  {busy ? <span className="spinner" /> : <Play size={13} />} Run now
                </button>
                {sessionId && (
                  <>
                    <button className="btn btn-sm" onClick={() => controlSession("pause")}>Pause</button>
                    <button className="btn btn-sm" onClick={() => controlSession("resume")}>Resume</button>
                    <button className="btn btn-sm" onClick={() => controlSession("stop")}>Stop</button>
                    <button className="btn btn-sm" onClick={() => controlSession(session?.control === "user" ? "return-control" : "takeover")}>
                      {session?.control === "user" ? "Return control" : "Take over"}
                    </button>
                  </>
                )}
              </div>
              {session && (
                <div style={{ marginTop: 12 }}>
                  <div className="row-between" style={{ marginBottom: 6 }}>
                    <span className={`badge ${session.status === "COMPLETED" ? "badge-ok" : session.status === "FAILED" ? "badge-danger" : "badge-medium"}`}>{session.status}</span>
                    <span className="tiny faint">{session.current_action}</span>
                  </div>
                  {liveFrame && (
                    <img src={liveFrame} alt="Live frame" style={{ width: "100%", borderRadius: 12, border: "1px solid var(--line)" }} />
                  )}
                  {Array.isArray(session.steps) && session.steps.length > 0 && (
                    <div style={{ marginTop: 8 }}>
                      {session.steps.map((s: any, i: number) => (
                        <div key={i} className="tiny" style={{ padding: "4px 0" }}>
                          {i + 1}. {s.title || s.message} — <span className="faint">{s.status}</span>
                        </div>
                      ))}
                    </div>
                  )}
                </div>
              )}
            </div>

            <div className="card">
              <div className="row gap-8" style={{ marginBottom: 10 }}>
                <Play size={17} />
                <span className="strong">Plan a task</span>
              </div>
              <div className="field">
                <label className="field-label">Instruction</label>
                <textarea
                  className="textarea"
                  rows={4}
                  placeholder="Open https://example.com and take a screenshot of the page."
                  value={instruction}
                  onChange={(e) => setInstruction(e.target.value)}
                />
              </div>
              <button className="btn btn-primary" onClick={doPlan} disabled={busy || !instruction.trim()}>
                {busy ? <span className="spinner" /> : <ListChecks size={13} />} Generate plan
              </button>
              <div className="tiny faint" style={{ marginTop: 10 }}>
                The planner recognises a URL, <span className="mono">click &quot;selector&quot;</span>,{" "}
                <span className="mono">type &quot;text&quot; into &quot;selector&quot;</span>, <span className="mono">press &quot;Enter&quot;</span>,{" "}
                <span className="mono">scroll down 400</span>, <span className="mono">wait 2</span> and{" "}
                <span className="mono">screenshot</span>. It is deterministic (no LLM vision) — review the actions before executing.
              </div>
            </div>
          </div>

          {/* Plan review */}
          {plan && (
            <div className="card" style={{ marginBottom: 18, borderColor: "var(--line-strong)" }}>
              <div className="row-between" style={{ marginBottom: 10 }}>
                <div className="strong">Proposed actions ({plan.length})</div>
                <span className="badge badge-medium"><ShieldAlert size={10} /> awaiting your approval</span>
              </div>
              <div style={{ display: "flex", flexDirection: "column", gap: 6, marginBottom: 12 }}>
                {plan.map((a, i) => (
                  <div key={i} className="row gap-8 wrap" style={{ padding: "9px 10px", borderRadius: 14, background: "var(--surface-soft)", border: "1px solid var(--line)" }}>
                    <span className="badge tiny">{ACTION_ICON[a.type] ?? <Play size={11} />} {a.type}</span>
                    {a.target && <span className="mono tiny truncate" style={{ flex: 1 }}>{a.target}</span>}
                    {a.value && <span className="mono tiny faint truncate" style={{ maxWidth: 180 }}>{a.value}</span>}
                    <span className="small muted" style={{ marginLeft: a.target ? 0 : "auto" }}>{a.description}</span>
                  </div>
                ))}
              </div>
              {sensitiveInPlan && (
                <div className="small" style={{ color: "var(--warn)", marginBottom: 8 }}>
                  <ShieldAlert size={12} /> This plan includes sensitive actions (purchase / submit / delete / download). Explicit approval will be required.
                </div>
              )}
              <div className="row gap-8">
                <button className="btn btn-primary" onClick={() => doExecute(!sensitiveInPlan)} disabled={busy}>
                  {busy ? <span className="spinner" /> : <CheckCircle2 size={13} />} Approve &amp; execute
                </button>
                <button className="btn" onClick={() => setPlan(null)}>Discard</button>
              </div>
            </div>
          )}

          {results && (
            <div className="card" style={{ marginBottom: 18 }}>
              <div className="strong" style={{ marginBottom: 8 }}>Execution results</div>
              <pre className="code" style={{ fontSize: 11.5, maxHeight: 200, overflow: "auto" }}>{JSON.stringify(results, null, 2)}</pre>
            </div>
          )}

          {/* Activity */}
          <div className="row gap-8" style={{ marginBottom: 10 }}>
            <ListChecks size={17} />
            <div className="strong" style={{ fontSize: 15 }}>Activity log</div>
          </div>
          {activity.length === 0 ? (
            <div className="empty-state">
              <div className="empty-icon"><MonitorSmartphone size={20} /></div>
              <div className="muted">No computer-use activity yet.</div>
            </div>
          ) : (
            <div className="card" style={{ padding: 0, overflow: "hidden" }}>
              <table className="table">
                <thead><tr><th>Time</th><th>Action</th><th>Detail</th><th>OK</th></tr></thead>
                <tbody>
                  {[...activity].reverse().map((a, i) => (
                    <tr key={i}>
                      <td className="tiny muted" style={{ whiteSpace: "nowrap" }}>{relTime(a.ts)}</td>
                      <td className="small strong">{a.action}</td>
                      <td className="mono tiny muted truncate" style={{ maxWidth: 360 }}>{JSON.stringify(a.detail)}</td>
                      <td>{a.ok ? <CheckCircle2 size={13} style={{ color: "var(--ok)" }} /> : <XCircle size={13} style={{ color: "var(--danger)" }} />}</td>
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
