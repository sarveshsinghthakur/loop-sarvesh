"use client";

import React, { useCallback, useEffect, useState } from "react";
import {
  Settings, FolderOpen, Plus, Trash2, Save, ShieldAlert, Terminal, Database,
  KeyRound, RefreshCw, Sun, Moon, CheckCircle2, ScrollText, HardDrive, Cpu,
} from "lucide-react";
import { api } from "@/lib/api";
import { useApp } from "@/lib/store";

export default function SettingsPage() {
  const app = useApp();
  const [settings, setSettings] = useState<any>(null);
  const [secrets, setSecrets] = useState<string[]>([]);
  const [storage, setStorage] = useState<any | null>(null);
  const [logs, setLogs] = useState<string[]>([]);
  const [newDir, setNewDir] = useState("");
  const [saving, setSaving] = useState(false);
  const [tab, setTab] = useState<"general" | "logs" | "cli">("general");

  const load = useCallback(async () => {
    try {
      const [s, sec, st] = await Promise.all([
        api("/api/settings"),
        api("/api/settings/secrets"),
        api<any>("/api/storage").catch(() => null),
      ]);
      setSettings(s);
      setSecrets(sec.names ?? []);
      setStorage(st);
    } catch (e: any) {
      app.toast(e.message, "error");
    }
  }, [app]);

  useEffect(() => {
    load();
  }, [load]);

  const loadLogs = async () => {
    try {
      const res = await api("/api/settings/logs?limit=300");
      setLogs(res.lines ?? []);
      setTab("logs");
    } catch (e: any) {
      app.toast(e.message, "error");
    }
  };

  const patch = async (body: any) => {
    setSaving(true);
    try {
      const res = await api("/api/settings", { method: "PATCH", json: body });
      setSettings((s: any) => ({ ...s, ...(res.settings ?? body) }));
      app.toast("Settings saved", "ok");
    } catch (e: any) {
      app.toast(e.message, "error");
    } finally {
      setSaving(false);
    }
  };

  const addDir = async () => {
    const p = newDir.trim();
    if (!p) return;
    try {
      await api("/api/files/allowed-dirs", { method: "POST", json: { path: p } });
      setNewDir("");
      app.toast("Directory authorized", "ok");
      load();
    } catch (e: any) {
      app.toast(e.message, "error");
    }
  };

  const removeDir = async (p: string) => {
    try {
      await api(`/api/files/allowed-dirs?path=${encodeURIComponent(p)}`, { method: "DELETE" });
      app.toast("Authorization removed", "ok");
      load();
    } catch (e: any) {
      app.toast(e.message, "error");
    }
  };

  const Toggle = ({ k, label, desc, danger }: { k: string; label: string; desc: string; danger?: boolean }) => (
    <div className="row-between" style={{ padding: "11px 0", borderBottom: "1px solid var(--border)" }}>
      <div style={{ paddingRight: 16 }}>
        <div className="strong small" style={{ color: danger && settings?.[k] ? "var(--danger)" : undefined }}>{label}</div>
        <div className="tiny faint" style={{ lineHeight: 1.5, marginTop: 2 }}>{desc}</div>
      </div>
      <button
        type="button"
        role="switch"
        aria-checked={!!settings?.[k]}
        aria-label={label}
        className={`switch${settings?.[k] ? " on" : ""}${danger ? " danger" : ""}`}
        onClick={() => patch({ [k]: !settings?.[k] })}
        disabled={saving || !settings}
        title={settings?.[k] ? "Enabled — click to disable" : "Disabled — click to enable"}
      >
        <span aria-hidden="true" />
      </button>
    </div>
  );

  return (
    <>
      <div className="topbar">
        <div>
          <div className="topbar-title">Settings</div>
          <div className="topbar-sub">Permissions, behavior, storage, logs and security</div>
        </div>
        <button className="btn" onClick={load}><RefreshCw size={13} /> Refresh</button>
      </div>

      <div className="workspace">
        <div className="workspace-pad">
          <div className="tabs">
            <button className={`tab ${tab === "general" ? "active" : ""}`} onClick={() => setTab("general")}>General</button>
            <button className={`tab ${tab === "logs" ? "active" : ""}`} onClick={loadLogs}>Logs</button>
            <button className={`tab ${tab === "cli" ? "active" : ""}`} onClick={() => setTab("cli")}>CLI reference</button>
          </div>

          {tab === "general" && settings && (
            <>
              <h1 className="page-title"><FolderOpen size={18} style={{ verticalAlign: -3 }} /> Filesystem permissions</h1>
              <p className="page-desc">
                LOOP can only read files inside these directories. Everything else is rejected by the path guard — including
                <span className="mono"> ..</span> traversal and symlinks pointing outside. Uploads, quarantine and reports folders are managed automatically.
              </p>
              <div className="card" style={{ marginBottom: 24 }}>
                <div className="row gap-8 wrap" style={{ marginBottom: 12 }}>
                  <input className="input mono grow" style={{ minWidth: 240 }} placeholder="C:\Users\You\Downloads" value={newDir} onChange={(e) => setNewDir(e.target.value)} onKeyDown={(e) => e.key === "Enter" && addDir()} />
                  <button className="btn btn-primary" onClick={addDir}><Plus size={13} /> Authorize</button>
                </div>
                {settings.allowed_dirs.length === 0 ? (
                  <div className="small muted">No directories authorized yet.</div>
                ) : (
                  <div style={{ display: "flex", flexDirection: "column", gap: 6 }}>
                    {settings.allowed_dirs.map((d: string) => (
                      <div key={d} className="row-between" style={{ padding: "9px 10px", borderRadius: 14, background: "var(--surface-soft)", border: "1px solid var(--line)" }}>
                        <span className="mono small truncate">{d}</span>
                        <button type="button" className="icon-btn icon-btn-sm" style={{ color: "var(--error)" }} aria-label={`Remove authorization for ${d}`} title="Remove authorization" onClick={() => removeDir(d)}><Trash2 size={14} /></button>
                      </div>
                    ))}
                  </div>
                )}
              </div>

              <h1 className="page-title"><ShieldAlert size={18} style={{ verticalAlign: -3 }} /> Behavior &amp; safety</h1>
              <p className="page-desc">These switches change how much the agent may do without asking. The defaults are the safest.</p>
              <div className="card" style={{ marginBottom: 24 }}>
                <Toggle k="autonomous_mode" danger label="Autonomous mode"
                  desc="Lets the agent use write/send tools without per-action approval prompts. When off (recommended), every external or modifying action requires explicit approval." />
                <Toggle k="local_only" label="Local-only mode"
                  desc="Blocks sending file content to cloud AI providers. Use with a local provider such as Ollama." />
                <Toggle k="cloud_content_consent" label="Allow cloud content analysis"
                  desc="Explicit consent for sending scanned file snippets to cloud providers when local-only mode is off." />
                <Toggle k="scheduler_enabled" label="Enable scheduler"
                  desc="Runs enabled scheduled jobs (recurring scans/reports) while LOOP is serving. Off by default." />
                <div className="row-between" style={{ padding: "11px 0" }}>
                  <div style={{ paddingRight: 16 }}>
                    <div className="strong small">Max file size (MB)</div>
                    <div className="tiny faint" style={{ marginTop: 2 }}>Files larger than this are skipped by scanners and the upload endpoint.</div>
                  </div>
                  <input
                    className="input"
                    type="number"
                    min={1}
                    max={2048}
                    style={{ width: 100 }}
                    value={settings.max_file_size_mb}
                    onChange={(e) => setSettings({ ...settings, max_file_size_mb: Number(e.target.value) })}
                    onBlur={(e) => patch({ max_file_size_mb: Math.max(1, Number(e.target.value) || 50) })}
                  />
                </div>
              </div>

              <div className="grid grid-2" style={{ marginBottom: 24 }}>
                <div className="card">
                  <div className="row gap-8" style={{ marginBottom: 10 }}><HardDrive size={17} /><span className="strong">Storage</span></div>
                  <div className="ctx-row"><span>Data directory</span><b className="mono" title={settings.data_dir}>{settings.data_dir}</b></div>
                  <div className="ctx-row"><span>Database</span><b>{storage?.active?.label ?? "Local file (SQLite)"}</b></div>
                  <div className="ctx-row"><span>Outbound network</span><b>127.0.0.1 only (API)</b></div>
                  <div className="tiny faint" style={{ marginTop: 8, lineHeight: 1.5 }}>The local API binds to 127.0.0.1 and requires a per-install token for every call.</div>
                  <a href="/setup" className="btn btn-sm" style={{ marginTop: 10 }}><Database size={12} /> Local file or Neon…</a>
                </div>
                <div className="card">
                  <div className="row gap-8" style={{ marginBottom: 10 }}><KeyRound size={17} /><span className="strong">Encrypted vault</span></div>
                  {secrets.length === 0 ? (
                    <div className="small muted">No secrets stored yet. API keys and OAuth tokens appear here by name only — values are never shown.</div>
                  ) : (
                    <div className="row wrap gap-4">
                      {secrets.map((n) => <span key={n} className="badge tiny mono">{n.replace(/:[a-f0-9]{32}:/, ":…:")}</span>)}
                    </div>
                  )}
                  <div className="tiny faint" style={{ marginTop: 8, lineHeight: 1.5 }}>Sealed with Fernet; master key comes from the OS keyring or an ACL-restricted key file. Values never reach the browser or logs.</div>
                </div>
              </div>

              <div className="card">
                <div className="row gap-8" style={{ marginBottom: 10 }}><Sun size={17} /><span className="strong">Appearance</span></div>
                <div className="row gap-8">
                  <button className={`btn ${app.theme === "dark" ? "btn-primary" : ""}`} onClick={() => app.theme !== "dark" && app.toggleTheme()}><Moon size={13} /> Dark</button>
                  <button className={`btn ${app.theme === "light" ? "btn-primary" : ""}`} onClick={() => app.theme !== "light" && app.toggleTheme()}><Sun size={13} /> Light</button>
                </div>
              </div>

              <div className="card mt-16" style={{ borderColor: "color-mix(in srgb, var(--warn) 30%, var(--border))" }}>
                <div className="row gap-8" style={{ marginBottom: 6 }}>
                  <ShieldAlert size={14} style={{ color: "var(--warn)" }} />
                  <span className="strong small">Security notice</span>
                </div>
                <div className="small muted" style={{ lineHeight: 1.65 }}>
                  LOOP is a supplementary analysis tool and does not replace a maintained antivirus. A clean scan does not prove a file is safe.
                  The agent acts only through registered tools, and external actions are gated behind approval unless you enable autonomous mode.
                  Files you scan are never executed, and remediation never overwrites originals.
                </div>
              </div>
            </>
          )}

          {tab === "logs" && (
            <>
              <div className="row-between" style={{ marginBottom: 12 }}>
                <div>
                  <h1 className="page-title" style={{ margin: 0 }}><ScrollText size={18} style={{ verticalAlign: -3 }} /> Runtime logs</h1>
                  <div className="small muted">Secrets are redacted before they reach the log file.</div>
                </div>
                <button className="btn" onClick={loadLogs}><RefreshCw size={13} /> Reload</button>
              </div>
              {logs.length === 0 ? (
                <div className="empty-state"><div className="empty-icon"><ScrollText size={20} /></div><div className="muted">No log lines yet. Start LOOP and run a scan.</div></div>
              ) : (
                <pre className="code" style={{ fontSize: 11, maxHeight: "70vh", overflow: "auto", whiteSpace: "pre-wrap" }}>{logs.join("\n")}</pre>
              )}
            </>
          )}

          {tab === "cli" && (
            <>
              <h1 className="page-title"><Terminal size={18} style={{ verticalAlign: -3 }} /> CLI reference</h1>
              <p className="page-desc">The CLI shares the same core as the GUI and respects the same filesystem allowlist and approvals.</p>
              <div className="card" style={{ marginBottom: 14 }}>
                <div className="strong" style={{ marginBottom: 8 }}>Everyday commands</div>
                <pre className="code" style={{ fontSize: 12, whiteSpace: "pre-wrap" }}>{`# Interactive agent
loop

# Start the local API + GUI backend
loop serve

# Authorize a directory (required before scanning it)
loop files allow "C:\\Users\\You\\Downloads\\project"
loop files list

# Scan and remediate (preview by default; --apply writes sanitized copies)
loop scan "C:\\Users\\You\\Downloads\\project" --recursive --report report.json
loop remediate "C:\\Users\\You\\Downloads\\project" --output .\\cleaned --apply

# Providers (interactive prompts)
loop models providers
loop models add
loop models list
loop models test [provider_id]

# Connectors and conversations (interactive prompts)
loop connectors list
loop connectors configure google-drive
loop chat list

# Platform status
loop status`}</pre>
              </div>
              <div className="card">
                <div className="strong" style={{ marginBottom: 8 }}>Python fallback (no console script)</div>
                <pre className="code" style={{ fontSize: 12, whiteSpace: "pre-wrap" }}>{`python -m cli.main --help
python -m cli.main scan "C:\\path\\to\\folder" --recursive
python -m uvicorn backend.api.app:app --host 127.0.0.1 --port 8765`}</pre>
              </div>
            </>
          )}
        </div>
      </div>
    </>
  );
}
