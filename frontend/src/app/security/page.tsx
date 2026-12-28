"use client";

import React, { useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  ShieldCheck, ShieldAlert, Play, FolderOpen, FileText, Upload, Wrench,
  Download, Trash2, Eye, CheckCircle2, AlertTriangle, XCircle, X,
  RotateCcw, Lock, Clock, ArrowUpRight,
} from "lucide-react";
import { api, fmtBytes, relTime, uploadOne } from "@/lib/api";
import { useApp } from "@/lib/store";

const SEV_ORDER = ["Critical", "High", "Medium", "Low", "Informational"];

function sevBadge(sev: string) {
  const cls = { Critical: "badge-critical", High: "badge-high", Medium: "badge-medium", Low: "badge-low", Informational: "badge-info" }[sev] ?? "";
  return `badge ${cls}`;
}

function statusBadge(st: string) {
  const map: Record<string, string> = { confirmed: "badge-danger", suspicious: "badge-medium", vulnerability: "badge-low", info: "badge-info" };
  return `badge ${map[st] ?? ""}`;
}

export default function SecurityPage() {
  const app = useApp();
  const [dash, setDash] = useState<any>(null);
  const [scanners, setScanners] = useState<any[]>([]);
  const [scans, setScans] = useState<any[]>([]);
  const [selected, setSelected] = useState<any>(null);
  const [path, setPath] = useState("");
  const [recursive, setRecursive] = useState(true);
  const [live, setLive] = useState<{ scan_id?: string; progress?: number; current?: string; scanned?: number; total?: number; findings?: number } | null>(null);
  const [tab, setTab] = useState<"findings" | "history" | "quarantine" | "remediation">("findings");
  const [sevFilter, setSevFilter] = useState<string>("all");
  const [scanFilter, setScanFilter] = useState<string>("all");
  const [quarantine, setQuarantine] = useState<any[]>([]);
  const [remediation, setRemediation] = useState<any[]>([]);
  const [inspect, setInspect] = useState<any>(null);
  const [proposal, setProposal] = useState<any>(null);
  const [outDir, setOutDir] = useState("");
  const [busy, setBusy] = useState(false);
  const [starting, setStarting] = useState(false);
  const fileRef = useRef<HTMLInputElement>(null);
  const [allowed, setAllowed] = useState<string[]>([]);

  const loadDashboard = useCallback(async () => {
    try {
      const [d, sc, sl, al, q, r] = await Promise.all([
        api("/api/security/dashboard"),
        api("/api/security/scanners"),
        api("/api/security/scans"),
        api("/api/files/allowed-dirs"),
        api("/api/quarantine"),
        api("/api/remediation/records"),
      ]);
      setDash(d);
      setScanners(sc);
      setScans(sl);
      setAllowed(al.allowed_dirs ?? []);
      setQuarantine(q);
      setRemediation(r);
    } catch (e: any) {
      app.toast(e.message, "error");
    }
  }, [app]);

  useEffect(() => { loadDashboard(); }, [loadDashboard]);

  // live events from the WS bus
  useEffect(() => {
    if (!app.events.length) return;
    const e = app.events[0];
    if (e.type !== "scan.progress" && e.type !== "scan.done") return;
    if (e.type === "scan.progress") {
      setLive(e.detail);
      return;
    }
    setLive(null);
    setStarting(false);
    app.toast(`Scan complete — ${e.detail?.stats?.findings ?? 0} findings`, "ok");
    loadDashboard();
    if (e.detail?.scan_id) openScan(e.detail.scan_id);
  }, [app.events]); // eslint-disable-line react-hooks/exhaustive-deps

  const openScan = async (id: string) => {
    try {
      const s = await api(`/api/security/scans/${id}`);
      setSelected(s);
      setTab("findings");
    } catch (e: any) {
      app.toast(e.message, "error");
    }
  };

  const startScan = async () => {
    if (!path.trim()) return app.toast("Enter a file or folder path", "error");
    setStarting(true);
    setLive({ current: "queued…" });
    try {
      const res = await api("/api/security/scans", { method: "POST", json: { path: path.trim(), recursive, source: "local" } });
      setLive({ scan_id: res.scan_id, current: "starting…", progress: 0 });
      // fallback poll if websocket isn't connected
      pollScan(res.scan_id);
    } catch (e: any) {
      setStarting(false);
      setLive(null);
      app.toast(e.message, "error");
    }
  };

  const pollScan = async (id: string) => {
    for (let i = 0; i < 120; i++) {
      await new Promise((r) => setTimeout(r, 700));
      try {
        const s = await api(`/api/security/scans/${id}`);
        if (s.status === "done") {
          setLive(null);
          setStarting(false);
          await loadDashboard();
          openScan(id);
          return;
        }
      } catch {}
    }
    setStarting(false);
  };

  const uploadAndScan = async (file: File) => {
    setBusy(true);
    try {
      const up = await uploadOne("/api/files/upload", file);
      setOutDir((d) => d);
      setPath(up.path);
      app.toast(`Uploaded ${file.name} → scanning`, "ok");
      setBusy(false);
      // trigger scan of the uploaded copy
      setStarting(true);
      setLive({ current: "queued…" });
      const res = await api("/api/security/scans", { method: "POST", json: { path: up.path, recursive: false, source: "upload" } });
      setLive({ scan_id: res.scan_id, current: "starting…", progress: 0 });
      pollScan(res.scan_id);
    } catch (e: any) {
      setBusy(false);
      app.toast(e.message, "error");
    }
  };

  const findings: any[] = selected?.findings ?? [];
  const filtered = useMemo(() => {
    return findings
      .filter((f) => sevFilter === "all" || f.severity === sevFilter)
      .filter((f) => scanFilter === "all" || f.detection_status === scanFilter)
      .sort((a, b) => SEV_ORDER.indexOf(a.severity) - SEV_ORDER.indexOf(b.severity));
  }, [findings, sevFilter, scanFilter]);

  const sevCounts = useMemo(() => {
    const c: Record<string, number> = {};
    for (const f of findings) c[f.severity] = (c[f.severity] ?? 0) + 1;
    return c;
  }, [findings]);

  const proposeRemediation = async (f: any) => {
    setBusy(true);
    try {
      const dir = outDir.trim() || `${(await api<any>("/api/settings")).data_dir}\\cleaned`;
      const res = await api("/api/remediation/propose", { method: "POST", json: { finding: f, output_dir: dir } });
      setProposal({ ...res, finding: f });
      if (!res.automatable) app.toast(res.reason, "info");
    } catch (e: any) {
      app.toast(e.message, "error");
    } finally {
      setBusy(false);
    }
  };

  const applyRemediation = async () => {
    if (!proposal) return;
    setBusy(true);
    try {
      const res = await api("/api/remediation/apply", {
        method: "POST",
        json: { proposal: { ...proposal, finding_id: proposal.finding_id }, scan_id: selected?.id ?? null, verify: true },
      });
      app.toast(`Remediation ${res.status} → ${res.output_path}`, "ok");
      setProposal(null);
      loadDashboard();
      if (selected) openScan(selected.id);
    } catch (e: any) {
      app.toast(e.message, "error");
    } finally {
      setBusy(false);
    }
  };

  const quarantineFinding = async (f: any) => {
    try {
      await api("/api/quarantine", { method: "POST", json: { path: f.file_path, reason: f.threat_category } });
      app.toast(`Quarantined ${f.file_name} (copy stored; original untouched)`, "ok");
      loadDashboard();
    } catch (e: any) {
      app.toast(e.message, "error");
    }
  };

  const restore = async (q: any) => {
    try {
      const res = await api(`/api/quarantine/${q.id}/restore`, { method: "POST", json: {} });
      app.toast(`Restored to ${res.restored_to}`, "ok");
      loadDashboard();
    } catch (e: any) {
      app.toast(e.message, "error");
    }
  };

  const deleteQuarantine = async (q: any) => {
    if (!confirm("Delete this quarantined copy? The original path is not affected.")) return;
    try {
      await api(`/api/quarantine/${q.id}`, { method: "DELETE" });
      loadDashboard();
    } catch (e: any) {
      app.toast(e.message, "error");
    }
  };

  const exportReport = async () => {
    if (!selected) return;
    const blob = new Blob([JSON.stringify(selected, null, 2)], { type: "application/json" });
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = `loop-scan-${selected.id.slice(0, 8)}.json`;
    a.click();
    URL.revokeObjectURL(url);
  };

  const addDir = async () => {
    const p = prompt("Authorize a directory for scanning (full path):");
    if (!p) return;
    try {
      await api("/api/files/allowed-dirs", { method: "POST", json: { path: p } });
      app.toast("Directory authorized", "ok");
      loadDashboard();
    } catch (e: any) {
      app.toast(e.message, "error");
    }
  };

  return (
    <>
      <div className="topbar">
        <div>
          <div className="topbar-title">Security Scanner</div>
          <div className="topbar-sub">Layered static analysis · ClamAV · YARA · Bandit · Semgrep · pip-audit · npm audit · heuristics</div>
        </div>
        <button className="btn" onClick={loadDashboard}><RotateCcw size={13} /> Refresh</button>
      </div>

      <div className="workspace">
        <div className="workspace-pad">
          <h1 className="page-title">Security overview</h1>
          <p className="page-desc">LOOP is an additional analysis layer, not a replacement for a maintained antivirus. A clean scan does not guarantee a file is safe.</p>

          {dash && (
            <div className="grid grid-4" style={{ marginBottom: 18 }}>
              <Stat label="Files scanned" value={dash.total_files_scanned} icon={<FileText size={14} />} />
              <Stat label="Suspicious files" value={dash.suspicious_files} icon={<AlertTriangle size={14} />} tone="warn" />
              <Stat label="Confirmed detections" value={dash.confirmed_detections} icon={<ShieldAlert size={14} />} tone="danger" />
              <Stat label="Vulnerabilities" value={dash.vulnerabilities} icon={<ShieldCheck size={14} />} tone="accent" />
              <Stat label="Quarantined" value={dash.files_quarantined} icon={<Lock size={14} />} />
              <Stat label="Remediated" value={dash.files_remediated} icon={<Wrench size={14} />} tone="ok" />
              <Stat label="Total scans" value={dash.total_scans} icon={<Play size={14} />} />
              <Stat label="Latest scan" value={dash.latest_scan ? relTime(dash.latest_scan) : "—"} icon={<Clock size={14} />} small />
            </div>
          )}

          {/* Scan form */}
          <div className="card" style={{ marginBottom: 18 }}>
            <div className="row-between" style={{ marginBottom: 10 }}>
              <div className="row gap-8">
                <ShieldCheck size={16} style={{ color: "var(--accent)" }} />
                <span className="strong">New scan</span>
              </div>
              <button className="btn btn-sm" onClick={addDir}><FolderOpen size={12} /> Authorize directory</button>
            </div>
            <div className="row gap-8 wrap">
              <div className="grow" style={{ minWidth: 260 }}>
                <input
                  className="input mono"
                  placeholder="File or folder path, e.g. C:\Users\You\Downloads\project"
                  value={path}
                  onChange={(e) => setPath(e.target.value)}
                  onKeyDown={(e) => e.key === "Enter" && startScan()}
                  list="allowed-dirs"
                />
                <datalist id="allowed-dirs">{allowed.map((d) => <option key={d} value={d} />)}</datalist>
              </div>
              <label className="row gap-4 small muted" style={{ cursor: "pointer" }}>
                <input type="checkbox" checked={recursive} onChange={(e) => setRecursive(e.target.checked)} /> recursive
              </label>
              <button className="btn btn-primary" onClick={startScan} disabled={starting}>
                {starting ? <span className="spinner" /> : <Play size={13} />} Start scan
              </button>
              <input ref={fileRef} type="file" hidden onChange={(e) => { const f = e.target.files?.[0]; if (f) uploadAndScan(f); e.target.value = ""; }} />
              <button className="btn" onClick={() => fileRef.current?.click()} disabled={busy}>
                {busy ? <span className="spinner" /> : <Upload size={13} />} Upload & scan
              </button>
            </div>
            {allowed.length > 0 && (
              <div className="row wrap gap-4" style={{ marginTop: 9 }}>
                <span className="tiny faint">Authorized:</span>
                {allowed.slice(0, 4).map((d) => <span key={d} className="badge tiny mono">{d}</span>)}
                {allowed.length > 4 && <span className="tiny faint">+{allowed.length - 4} more</span>}
              </div>
            )}
            {live && (
              <div style={{ marginTop: 12 }}>
                <div className="row-between small" style={{ marginBottom: 5 }}>
                  <span className="row gap-8"><span className="spinner" /> <span className="mono truncate" style={{ maxWidth: 420 }}>{live.current ?? "scanning…"}</span></span>
                  <span className="muted">{live.scanned ?? 0}/{live.total ?? "?"} files · {live.findings ?? 0} findings</span>
                </div>
                <div className="progress"><div className="progress-bar" style={{ width: `${Math.max(4, (live.progress ?? 0) * 100)}%` }} /></div>
              </div>
            )}
          </div>

          {/* Scanner availability */}
          <div className="card" style={{ marginBottom: 18 }}>
            <div className="strong" style={{ marginBottom: 9 }}>Detection engines</div>
            <div className="grid grid-3">
              {scanners.map((s) => (
                <div key={s.name} className="row gap-8" style={{ padding: "9px 10px", borderRadius: 14, background: "var(--surface-soft)", border: "1px solid var(--line)" }}>
                  {s.available
                    ? <CheckCircle2 size={14} style={{ color: "var(--ok)", flexShrink: 0 }} />
                    : <XCircle size={14} style={{ color: "var(--text-faint)", flexShrink: 0 }} />}
                  <div style={{ minWidth: 0 }}>
                    <div className="strong small mono">{s.name}</div>
                    <div className="tiny faint truncate" title={s.available ? s.description : s.reason}>
                      {s.available ? "available" : s.reason}
                    </div>
                  </div>
                </div>
              ))}
            </div>
          </div>

          {/* Tabs */}
          <div className="tabs">
            <button className={`tab ${tab === "findings" ? "active" : ""}`} onClick={() => setTab("findings")}>Findings {selected ? `(${findings.length})` : ""}</button>
            <button className={`tab ${tab === "history" ? "active" : ""}`} onClick={() => setTab("history")}>Scan history ({scans.length})</button>
            <button className={`tab ${tab === "remediation" ? "active" : ""}`} onClick={() => setTab("remediation")}>Remediation ({remediation.length})</button>
            <button className={`tab ${tab === "quarantine" ? "active" : ""}`} onClick={() => setTab("quarantine")}>Quarantine ({quarantine.length})</button>
          </div>

          {tab === "findings" && (
            !selected ? (
              <div className="empty-state">
                <div className="empty-icon"><ShieldCheck size={20} /></div>
                <div className="strong" style={{ color: "var(--text)" }}>No scan selected</div>
                <div className="small mt-8">Start a scan above or select one from Scan history.</div>
              </div>
            ) : (
              <div>
                <div className="card" style={{ marginBottom: 12, padding: 13 }}>
                  <div className="row-between wrap gap-8">
                    <div>
                      <div className="strong mono small truncate" style={{ maxWidth: 520 }}>{selected.root}</div>
                      <div className="tiny faint">Scan {selected.id.slice(0, 8)} · {relTime(selected.finished_at || selected.created_at)} · {selected.stats?.scanned ?? 0} files · {selected.stats?.findings ?? 0} findings</div>
                    </div>
                    <div className="row gap-8">
                      <button className="btn btn-sm" onClick={exportReport}><Download size={12} /> Export report</button>
                    </div>
                  </div>
                  {selected.stats?.scanners_unavailable && Object.keys(selected.stats.scanners_unavailable).length > 0 && (
                    <div className="tiny faint" style={{ marginTop: 8 }}>
                      Not available during this scan: {Object.keys(selected.stats.scanners_unavailable).join(", ")} — findings rely only on the engines that ran.
                    </div>
                  )}
                  <div className="row wrap gap-4" style={{ marginTop: 10 }}>
                    <span className="tiny faint">Severity:</span>
                    <button className={`badge ${sevFilter === "all" ? "badge-ok" : ""}`} onClick={() => setSevFilter("all")}>all {findings.length}</button>
                    {SEV_ORDER.filter((s) => sevCounts[s]).map((s) => (
                      <button key={s} className={`${sevBadge(s)}`} style={{ cursor: "pointer", opacity: sevFilter === s ? 1 : 0.75 }} onClick={() => setSevFilter(s)}>
                        {s} {sevCounts[s]}
                      </button>
                    ))}
                    <span className="grow" />
                    <select className="select" style={{ width: "auto", padding: "3px 7px", fontSize: 11 }} value={scanFilter} onChange={(e) => setScanFilter(e.target.value)}>
                      <option value="all">all statuses</option>
                      <option value="confirmed">confirmed</option>
                      <option value="suspicious">suspicious</option>
                      <option value="vulnerability">vulnerability</option>
                      <option value="info">info</option>
                    </select>
                  </div>
                </div>

                {filtered.length === 0 ? (
                  <div className="empty-state">
                    <div className="empty-icon"><CheckCircle2 size={20} /></div>
                    <div className="strong" style={{ color: "var(--text)" }}>No findings match the filter</div>
                    <div className="small mt-8">This does not guarantee the files are safe — only that the available engines reported nothing.</div>
                  </div>
                ) : (
                  <div className="card" style={{ padding: 0, overflow: "hidden" }}>
                    <table className="table">
                      <thead>
                        <tr><th>Severity</th><th>Status</th><th>File</th><th>Category</th><th>Scanner</th><th>Conf.</th><th></th></tr>
                      </thead>
                      <tbody>
                        {filtered.map((f) => (
                          <tr key={f.id}>
                            <td><span className={sevBadge(f.severity)}>{f.severity}</span></td>
                            <td><span className={statusBadge(f.detection_status)}>{f.detection_status}</span></td>
                            <td><div className="strong small truncate" style={{ maxWidth: 200 }} title={f.file_path}>{f.file_name}</div><div className="tiny faint">{fmtBytes(f.file_size)}</div></td>
                            <td className="small" style={{ maxWidth: 230 }}>{f.threat_category}</td>
                            <td className="mono tiny">{f.scanner}</td>
                            <td className="tiny muted">{f.confidence}</td>
                            <td>
                              <div className="row gap-4">
                                <button type="button" className="icon-btn icon-btn-sm" aria-label={`Inspect ${f.file_name}`} title="Inspect" onClick={() => setInspect(f)}><Eye size={14} /></button>
                                {f.auto_remediable && <button type="button" className="icon-btn icon-btn-sm" aria-label={`Preview remediation for ${f.file_name}`} title="Preview remediation" onClick={() => proposeRemediation(f)}><Wrench size={14} /></button>}
                                <button type="button" className="icon-btn icon-btn-sm" aria-label={`Quarantine ${f.file_name}`} title="Quarantine (copy; original untouched)" onClick={() => quarantineFinding(f)}><Lock size={14} /></button>
                              </div>
                            </td>
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  </div>
                )}
              </div>
            )
          )}

          {tab === "history" && (
            scans.length === 0 ? (
              <div className="empty-state"><div className="empty-icon"><Clock size={20} /></div><div className="muted">No scans yet.</div></div>
            ) : (
              <div className="card" style={{ padding: 0, overflow: "hidden" }}>
                <table className="table">
                  <thead><tr><th>Started</th><th>Root</th><th>Source</th><th>Files</th><th>Findings</th><th>Status</th><th></th></tr></thead>
                  <tbody>
                    {scans.map((s) => (
                      <tr key={s.id}>
                        <td className="small">{relTime(s.created_at)}</td>
                        <td className="mono small truncate" style={{ maxWidth: 280 }}>{s.root}</td>
                        <td><span className="badge tiny">{s.source}</span></td>
                        <td className="small">{s.stats?.scanned ?? 0}</td>
                        <td className="small">{s.findings_count ?? 0}</td>
                        <td><span className={`badge tiny ${s.status === "done" ? "badge-ok" : ""}`}>{s.status}</span></td>
                        <td><button className="btn btn-sm" onClick={() => openScan(s.id)}>Open <ArrowUpRight size={11} /></button></td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )
          )}

          {tab === "remediation" && (
            remediation.length === 0 ? (
              <div className="empty-state"><div className="empty-icon"><Wrench size={20} /></div><div className="muted">No remediations yet. Preview a finding to propose a safe change.</div></div>
            ) : (
              <div style={{ display: "flex", flexDirection: "column", gap: 10 }}>
                {remediation.map((r) => (
                  <div key={r.id} className="card">
                    <div className="row-between">
                      <div className="mono small truncate" style={{ maxWidth: 420 }}>{r.source_path}</div>
                      <span className={`badge ${r.status === "verified" || r.status === "applied" ? "badge-ok" : r.status === "failed" ? "badge-danger" : "badge-medium"}`}>{r.status}</span>
                    </div>
                    <div className="tiny faint" style={{ marginTop: 3 }}>→ {r.output_path} · {relTime(r.created_at)}</div>
                  </div>
                ))}
              </div>
            )
          )}

          {tab === "quarantine" && (
            quarantine.length === 0 ? (
              <div className="empty-state"><div className="empty-icon"><Lock size={20} /></div><div className="muted">Nothing quarantined.</div></div>
            ) : (
              <div className="card" style={{ padding: 0, overflow: "hidden" }}>
                <table className="table">
                  <thead><tr><th>File</th><th>Original path</th><th>SHA-256</th><th>Reason</th><th>Status</th><th></th></tr></thead>
                  <tbody>
                    {quarantine.map((q) => (
                      <tr key={q.id}>
                        <td className="strong small">{q.original_path.split(/[\\/]/).pop()}</td>
                        <td className="mono tiny truncate" style={{ maxWidth: 220 }}>{q.original_path}</td>
                        <td className="mono tiny">{q.sha256.slice(0, 16)}…</td>
                        <td className="small">{q.reason}</td>
                        <td><span className={`badge tiny ${q.restored ? "badge-ok" : "badge-medium"}`}>{q.restored ? "restored" : "quarantined"}</span></td>
                        <td>
                          <div className="row gap-4">
                            <button type="button" className="btn btn-sm" onClick={() => restore(q)}><RotateCcw size={12} /> Restore</button>
                            <button type="button" className="icon-btn icon-btn-sm" aria-label="Delete quarantined copy" title="Delete quarantined copy" style={{ color: "var(--error)" }} onClick={() => deleteQuarantine(q)}><Trash2 size={14} /></button>
                          </div>
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )
          )}
        </div>
      </div>

      {/* Inspect modal */}
      {inspect && (
        <div className="modal-backdrop" onClick={() => setInspect(null)}>
          <div className="modal" style={{ maxWidth: 640 }} onClick={(e) => e.stopPropagation()}>
            <div className="modal-title">
              <span className="row gap-8"><Eye size={16} /> Finding inspection</span>
              <button type="button" className="icon-btn icon-btn-sm" aria-label="Close finding inspection" onClick={() => setInspect(null)}><X size={16} /></button>
            </div>
            <div className="row gap-8 wrap" style={{ marginBottom: 10 }}>
              <span className={sevBadge(inspect.severity)}>{inspect.severity}</span>
              <span className={statusBadge(inspect.detection_status)}>{inspect.detection_status}</span>
              <span className="badge">{inspect.scanner}</span>
              <span className="badge">confidence: {inspect.confidence}</span>
            </div>
            <div className="strong" style={{ marginBottom: 4 }}>{inspect.file_name}</div>
            <div className="mono tiny faint" style={{ marginBottom: 10, wordBreak: "break-all" }}>{inspect.file_path}</div>
            <div className="field"><div className="field-label">Threat category</div><div className="small">{inspect.threat_category}</div></div>
            <div className="field"><div className="field-label">Explanation</div><div className="small muted" style={{ lineHeight: 1.6 }}>{inspect.explanation}</div></div>
            <div className="field"><div className="field-label">Evidence</div>
              <pre className="code" style={{ fontSize: 11, whiteSpace: "pre-wrap" }}>{JSON.stringify(inspect.evidence, null, 2)}</pre>
            </div>
            <div className="field"><div className="field-label">Recommended remediation</div><div className="small muted" style={{ lineHeight: 1.6 }}>{inspect.remediation}</div></div>
            <div className="field"><div className="field-label">SHA-256</div><div className="mono tiny" style={{ wordBreak: "break-all" }}>{inspect.sha256}</div></div>
            <div className="row gap-8 mt-12">
              {inspect.auto_remediable && (
                <button className="btn btn-primary" onClick={() => { const f = inspect; setInspect(null); proposeRemediation(f); }}><Wrench size={13} /> Preview remediation</button>
              )}
              <button className="btn" onClick={() => { const f = inspect; setInspect(null); quarantineFinding(f); }}><Lock size={13} /> Quarantine</button>
            </div>
          </div>
        </div>
      )}

      {/* Remediation preview modal */}
      {proposal && (
        <div className="modal-backdrop" onClick={() => setProposal(null)}>
          <div className="modal" style={{ maxWidth: 760 }} onClick={(e) => e.stopPropagation()}>
            <div className="modal-title">
              <span className="row gap-8"><Wrench size={16} /> Remediation preview</span>
              <button type="button" className="icon-btn icon-btn-sm" aria-label="Close remediation preview" onClick={() => setProposal(null)}><X size={16} /></button>
            </div>
            <div className="small muted" style={{ marginBottom: 10 }}>
              Original file is preserved. A sanitized copy will be written to a separate output folder and re-scanned.
            </div>
            <div className="field">
              <label className="field-label">Output folder</label>
              <input className="input mono" value={outDir} onChange={(e) => setOutDir(e.target.value)} placeholder="C:\Users\You\Documents\loop-cleaned" />
              <div className="tiny faint" style={{ marginTop: 3 }}>
                Target: <span className="mono">{proposal.output_path || "—"}</span>
              </div>
            </div>
            {proposal.automatable ? (
              <>
                <div className="field">
                  <div className="field-label">Proposed changes ({proposal.changes?.length ?? 0})</div>
                  {(proposal.changes ?? []).map((c: any, i: number) => (
                    <div key={i} className="row gap-8" style={{ marginBottom: 4 }}>
                      <span className="badge tiny">{c.action}</span>
                      <span className="tiny muted">line {c.line}</span>
                      <span className="mono tiny truncate">{c.snippet}</span>
                    </div>
                  ))}
                </div>
                <div className="field">
                  <div className="field-label">Unified diff</div>
                  <pre className="code" style={{ maxHeight: 280, overflow: "auto", fontSize: 11.5 }}>{proposal.patch}</pre>
                </div>
                <div className="row gap-8">
                  <button className="btn btn-primary" onClick={applyRemediation} disabled={busy}>
                    {busy ? <span className="spinner" /> : <CheckCircle2 size={13} />} Apply — write sanitized copy
                  </button>
                  <button className="btn" onClick={() => setProposal(null)}>Cancel</button>
                </div>
              </>
            ) : (
              <>
                <div className="card" style={{ borderColor: "color-mix(in srgb, var(--warn) 40%, var(--border))", marginBottom: 12 }}>
                  <div className="strong" style={{ marginBottom: 4 }}>Not safely auto-remediable</div>
                  <div className="small muted">{proposal.reason}</div>
                </div>
                <div className="row gap-8">
                  <button className="btn btn-primary" onClick={() => { const f = proposal.finding; setProposal(null); quarantineFinding(f); }}><Lock size={13} /> Quarantine instead</button>
                  <button className="btn" onClick={() => setProposal(null)}>Close</button>
                </div>
              </>
            )}
          </div>
        </div>
      )}
    </>
  );
}

function Stat({ label, value, icon, tone, small }: { label: string; value: any; icon: React.ReactNode; tone?: string; small?: boolean }) {
  const color = tone === "danger" ? "var(--danger)" : tone === "warn" ? "var(--warn)" : tone === "ok" ? "var(--ok)" : tone === "accent" ? "var(--accent)" : "var(--text-dim)";
  return (
    <div className="stat-card">
      <div className="row gap-4 stat-label" style={{ color }}>{icon} {label}</div>
      <div className="stat-value" style={{ fontSize: small ? 16 : 24 }}>{value}</div>
    </div>
  );
}
