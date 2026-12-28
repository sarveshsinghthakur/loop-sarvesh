"use client";

import React, { useEffect, useState } from "react";
import {
  Code2, FolderOpen, Play, GitBranch, FileCode, CheckCircle2, ShieldAlert, Sparkles,
} from "lucide-react";
import { api } from "@/lib/api";
import { useApp } from "@/lib/store";

export default function CodingPage() {
  const app = useApp();
  const [root, setRoot] = useState("");
  const [instruction, setInstruction] = useState("");
  const [analysis, setAnalysis] = useState<any>(null);
  const [plan, setPlan] = useState<any>(null);
  const [preview, setPreview] = useState<any[]>([]);
  const [applyResult, setApplyResult] = useState<any>(null);
  const [command, setCommand] = useState("pytest -q");
  const [runOutput, setRunOutput] = useState<any>(null);
  const [busy, setBusy] = useState("");
  const [approveApply, setApproveApply] = useState(false);

  useEffect(() => {
    api<any>("/api/settings").then((s) => {
      const first = s?.allowed_dirs?.[0];
      if (first) setRoot(first);
    }).catch(() => {});
  }, []);

  const call = async (label: string, fn: () => Promise<void>) => {
    setBusy(label);
    try {
      await fn();
    } catch (e: any) {
      app.toast(e.message, "error");
    } finally {
      setBusy("");
    }
  };

  const analyze = () => call("analyze", async () => {
    setAnalysis(await api<any>("/api/coding/analyze", { method: "POST", json: { root } }));
    setPlan(null); setPreview([]); setApplyResult(null);
  });

  const makePlan = () => call("plan", async () => {
    const p = await api<any>("/api/coding/plan", { method: "POST", json: { instruction, root } });
    setPlan(p);
    setPreview(await api<any[]>(`/api/coding/plan/${p.id}/preview`));
  });

  const apply = () => call("apply", async () => {
    if (!approveApply) return app.toast("Tick the approval box first", "error");
    const result = await api<any>(`/api/coding/plan/${plan.id}/apply`, { method: "POST", json: { approved: true, backup: true } });
    setApplyResult(result);
    app.toast(`Applied ${result.files.filter((f: any) => f.ok).length} file(s)`, "ok");
    analyze();
  });

  const run = () => call("run", async () => {
    if (!approveApply) return app.toast("Tick the approval box first", "error");
    setRunOutput(await api<any>("/api/coding/run", { method: "POST", json: { root, command, approved: true } }));
  });

  const git = () => call("git", async () => {
    const status = await api<any>(`/api/coding/git?root=${encodeURIComponent(root)}&action=status`);
    app.toast((status.stdout || status.error || "git status empty").slice(0, 200), status.ok ? "ok" : "error");
  });

  return (
    <>
      <div className="topbar">
        <div>
          <div className="topbar-title">Coding Workspace</div>
          <div className="topbar-sub">Analyze a repository · plan full-file changes · review diffs · apply with backups</div>
        </div>
      </div>
      <div className="workspace">
        <div className="workspace-pad">
          <div className="card" style={{ marginBottom: 16 }}>
            <div className="grid grid-2">
              <div className="field">
                <label className="field-label">Workspace root (authorized folder)</label>
                <div className="row gap-4">
                  <input className="input mono" value={root} onChange={(e) => setRoot(e.target.value)} placeholder="C:/Users/You/project" />
                  <button className="btn" onClick={analyze} disabled={!root}>{busy === "analyze" ? <span className="spinner" /> : <FolderOpen size={13} />} Analyze</button>
                </div>
              </div>
              <div className="field">
                <label className="field-label">Instruction</label>
                <div className="row gap-4">
                  <input className="input" value={instruction} onChange={(e) => setInstruction(e.target.value)} placeholder="Add JWT authentication to this FastAPI app" />
                  <button className="btn btn-primary" onClick={makePlan} disabled={!root || !instruction}>{busy === "plan" ? <span className="spinner" /> : <Sparkles size={13} />} Plan</button>
                </div>
              </div>
            </div>
            <div className="row gap-8 mt-8">
              <button className="btn btn-sm" onClick={git}><GitBranch size={12} /> Git status</button>
              <label className="row gap-4 tiny muted" style={{ marginLeft: "auto" }}>
                <input type="checkbox" checked={approveApply} onChange={(e) => setApproveApply(e.target.checked)} />
                I approve writing files / running commands
              </label>
            </div>
          </div>

          <div className="grid grid-2" style={{ alignItems: "start" }}>
            <div style={{ display: "flex", flexDirection: "column", gap: 12 }}>
              {analysis && (
                <div className="card">
                  <div className="row gap-8" style={{ marginBottom: 8 }}><Code2 size={15} /> <span className="strong small">Repository</span></div>
                  <div className="ctx-row"><span>Files</span><b>{analysis.file_count}</b></div>
                  <div className="ctx-row"><span>Folders</span><b>{analysis.dir_count}</b></div>
                  <div className="ctx-row"><span>Size</span><b>{(analysis.total_bytes / 1024).toFixed(1)} KB</b></div>
                  <div className="ctx-row"><span>Manifests</span><b className="mono small">{(analysis.manifests || []).join(", ") || "—"}</b></div>
                  <div className="mt-8">
                    <div className="tiny faint" style={{ marginBottom: 4 }}>Languages</div>
                    <div className="row wrap gap-4">
                      {Object.entries(analysis.languages || {}).slice(0, 10).map(([lang, count]) => (
                        <span key={lang} className="badge tiny">{lang}: {String(count)}</span>
                      ))}
                    </div>
                  </div>
                </div>
              )}

              {plan && (
                <div className="card">
                  <div className="row gap-8" style={{ marginBottom: 8 }}>
                    <FileCode size={15} /> <span className="strong small">Plan · {plan.files.length} file(s)</span>
                  </div>
                  <p className="small muted">{plan.summary}</p>
                  {plan.files.map((f: any) => (
                    <div key={f.path} className="tiny mono" style={{ padding: "2px 0" }}>
                      <span className={f.action === "create" ? "badge badge-ok tiny" : "badge tiny"}>{f.action}</span> {f.path}
                    </div>
                  ))}
                  {plan.commands?.length > 0 && <div className="tiny faint mt-8">Commands planned: {plan.commands.join(" · ")}</div>}
                  <button className="btn btn-primary mt-12" onClick={apply} disabled={busy === "apply" || !approveApply}>
                    {busy === "apply" ? <span className="spinner" /> : <CheckCircle2 size={13} />} Apply with backups
                  </button>
                  {applyResult && <div className="tiny muted mt-8">Backups: <span className="mono">{applyResult.backup_dir}</span></div>}
                </div>
              )}
            </div>

            <div style={{ display: "flex", flexDirection: "column", gap: 12 }}>
              {preview.length > 0 && (
                <div className="card">
                  <div className="strong small" style={{ marginBottom: 8 }}>Preview (before → after)</div>
                  <div style={{ maxHeight: 360, overflow: "auto" }}>
                    {preview.map((p) => (
                      <div key={p.path} className="mt-8">
                        <div className="tiny mono">{p.path} <span className="faint">({p.action})</span></div>
                        <pre className="code" style={{ fontSize: 10.5, maxHeight: 180 }}>{p.diff.slice(0, 4000)}</pre>
                      </div>
                    ))}
                  </div>
                </div>
              )}

              <div className="card">
                <div className="row gap-8" style={{ marginBottom: 8 }}><Play size={15} /> <span className="strong small">Run an approved command</span></div>
                <div className="row gap-4">
                  <input className="input mono" value={command} onChange={(e) => setCommand(e.target.value)} />
                  <button className="btn" onClick={run} disabled={busy === "run" || !approveApply}>{busy === "run" ? <span className="spinner" /> : <Play size={13} />} Run</button>
                </div>
                {runOutput && (
                  <pre className="code mt-8" style={{ fontSize: 10.5, maxHeight: 240 }}>{runOutput.stdout || runOutput.stderr || runOutput.error || `exit ${runOutput.exit_code}`}</pre>
                )}
                <div className="tiny faint mt-8"><ShieldAlert size={10} /> Commands run inside the workspace with secret-looking env vars stripped.</div>
              </div>
            </div>
          </div>
        </div>
      </div>
    </>
  );
}
