"use client";

import React, { useCallback, useEffect, useState } from "react";
import { Database, HardDrive, Cloud, RefreshCw, CheckCircle2, AlertTriangle } from "lucide-react";
import { api } from "@/lib/api";
import { useApp } from "@/lib/store";

function buildNeonUrl(host: string, database: string, user: string, password: string): string {
  const h = host.trim().replace(/^https?:\/\//, "").replace(/\/+$/, "");
  const db = database.trim();
  const u = encodeURIComponent(user.trim());
  const p = encodeURIComponent(password);
  if (!h || !db || !u) return "";
  const auth = p ? `${u}:${p}` : u;
  return `postgresql://${auth}@${h}/${db}?sslmode=require`;
}

export default function SetupPage() {
  const app = useApp();
  const [status, setStatus] = useState<any | null>(null);
  const [loading, setLoading] = useState(true);
  const [choice, setChoice] = useState<"local" | "neon">("local");
  const [connStr, setConnStr] = useState("");
  const [host, setHost] = useState("");
  const [database, setDatabase] = useState("neondb");
  const [user, setUser] = useState("");
  const [password, setPassword] = useState("");
  const [useString, setUseString] = useState(false);
  const [copyLocal, setCopyLocal] = useState(true);
  const [tested, setTested] = useState<any | null>(null);
  const [busy, setBusy] = useState(false);
  const [saved, setSaved] = useState<string>("");

  const load = useCallback(async () => {
    setLoading(true);
    try {
      const st = await api<any>("/api/storage");
      setStatus(st);
      setChoice(st.active?.kind === "sqlite" ? "local" : "neon");
    } catch (e: any) {
      app.toast(e.message, "error");
    } finally {
      setLoading(false);
    }
  }, [app]);

  useEffect(() => {
    load();
  }, [load]);

  const neonUrl = useString ? connStr.trim() : buildNeonUrl(host, database, user, password);

  const testNeon = async () => {
    if (!neonUrl) {
      app.toast("Enter the Neon connection details first", "error");
      return;
    }
    setBusy(true);
    setTested(null);
    try {
      const res = await api<any>("/api/storage/test", { method: "POST", json: { url: neonUrl } });
      setTested(res);
      if (res.ok) app.toast(`Neon reachable in ${res.latency_ms} ms`, "ok");
      else app.toast(`Neon connection failed: ${res.error}`, "error");
    } catch (e: any) {
      app.toast(e.message, "error");
    } finally {
      setBusy(false);
    }
  };

  const useNeon = async () => {
    if (!neonUrl) {
      app.toast("Enter the Neon connection details first", "error");
      return;
    }
    setBusy(true);
    try {
      const res = await api<any>("/api/storage/apply", { method: "POST", json: { url: neonUrl, copy_local: copyLocal } });
      setSaved(res.message || "Saved. Restart LOOP to use the new database.");
      if (res.copied && Object.keys(res.copied).length > 0) {
        app.toast(`Copied ${Object.values(res.copied).reduce((a: any, b: any) => a + b, 0)} row(s) to Neon`, "ok");
      } else {
        app.toast("Saved. Restart LOOP to use Neon.", "ok");
      }
      await load();
    } catch (e: any) {
      app.toast(e.message, "error");
    } finally {
      setBusy(false);
    }
  };

  const useLocal = async () => {
    setBusy(true);
    try {
      const res = await api<any>("/api/storage/local", { method: "POST" });
      setSaved(res.message || "Saved. Restart LOOP to use the local file.");
      app.toast("Saved. Restart LOOP to use the local file.", "ok");
      await load();
    } catch (e: any) {
      app.toast(e.message, "error");
    } finally {
      setBusy(false);
    }
  };

  const active = status?.active;

  return (
    <>
      <div className="topbar">
        <div>
          <div className="topbar-title">Where LOOP saves data</div>
          <div className="topbar-sub">Keep everything in a local file, or use your Neon PostgreSQL database</div>
        </div>
        <button className="btn" onClick={load}><RefreshCw size={13} /> Refresh</button>
      </div>

      <div className="workspace">
        <div className="workspace-pad">
          {loading ? (
            <div className="row gap-8 muted small"><span className="spinner" /> Loading…</div>
          ) : (
            <>
              <div className="card" style={{ marginBottom: 16 }}>
                <div className="row gap-8" style={{ marginBottom: 8 }}>
                  <Database size={17} />
                  <span className="strong">Active storage</span>
                </div>
                <div className="ctx-row"><span>Type</span><b>{active?.label ?? "—"}</b></div>
                <div className="ctx-row"><span>Address</span><b className="mono" style={{ wordBreak: "break-all" }}>{active?.url || active?.path || "—"}</b></div>
                <div className="ctx-row"><span>Chosen by</span><b>{status?.source === "env" ? "LOOP_DATABASE_URL" : status?.source === "file" ? "saved choice" : "default (local file)"}</b></div>
                {status?.env_override && (
                  <div className="tiny" style={{ color: "var(--warn)", marginTop: 8, lineHeight: 1.5 }}>
                    LOOP_DATABASE_URL is set in your environment. It wins over a saved choice.
                  </div>
                )}
                {saved && (
                  <div className="row gap-8" style={{ marginTop: 10, color: "var(--ok, var(--text))" }}>
                    <CheckCircle2 size={14} />
                    <span className="small">{saved}</span>
                  </div>
                )}
              </div>

              <div className="grid grid-2" style={{ marginBottom: 16 }}>
                <button
                  type="button"
                  className="card"
                  onClick={() => setChoice("local")}
                  style={{ textAlign: "left", cursor: "pointer", borderColor: choice === "local" ? "var(--accent)" : undefined }}
                >
                  <div className="row gap-8" style={{ marginBottom: 8 }}>
                    <HardDrive size={18} />
                    <span className="strong">Local file (SQLite)</span>
                  </div>
                  <div className="small muted" style={{ lineHeight: 1.55 }}>
                    One file on this computer. No account, no network. Good for one machine.
                  </div>
                  <div className="tiny faint mono" style={{ marginTop: 8, wordBreak: "break-all" }}>{status?.local?.path}</div>
                </button>

                <button
                  type="button"
                  className="card"
                  onClick={() => setChoice("neon")}
                  style={{ textAlign: "left", cursor: "pointer", borderColor: choice === "neon" ? "var(--accent)" : undefined }}
                >
                  <div className="row gap-8" style={{ marginBottom: 8 }}>
                    <Cloud size={18} />
                    <span className="strong">Neon PostgreSQL</span>
                  </div>
                  <div className="small muted" style={{ lineHeight: 1.55 }}>
                    A hosted Postgres database. Use it from more than one computer. You need a Neon database and its connection details.
                  </div>
                </button>
              </div>

              {choice === "local" && (
                <div className="card">
                  <div className="small muted" style={{ lineHeight: 1.6, marginBottom: 12 }}>
                    Saving locally uses the file above. The Neon details stay unchanged if you already saved them.
                  </div>
                  <div className="row gap-8 wrap">
                    <button className="btn btn-primary" onClick={useLocal} disabled={busy || active?.kind === "sqlite"}>
                      {busy ? <span className="spinner" /> : <HardDrive size={13} />}
                      {active?.kind === "sqlite" ? "Local file is active" : "Use local file"}
                    </button>
                  </div>
                </div>
              )}

              {choice === "neon" && (
                <div className="card">
                  <div className="row-between wrap gap-8" style={{ marginBottom: 12 }}>
                    <div className="strong">Neon connection details</div>
                    <button className="btn btn-sm" onClick={() => setUseString((v) => !v)}>
                      {useString ? "Enter host, database, user and password" : "Paste one connection string"}
                    </button>
                  </div>

                  {useString ? (
                    <div className="field">
                      <label className="field-label" htmlFor="neon-url">Connection string</label>
                      <input
                        id="neon-url"
                        className="input mono"
                        value={connStr}
                        onChange={(e) => setConnStr(e.target.value)}
                        placeholder="postgresql://user:password@ep-xxx.region.aws.neon.tech/neondb?sslmode=require"
                        autoComplete="off"
                      />
                      <div className="tiny faint" style={{ marginTop: 3 }}>Copy it from the Neon dashboard: Connect → Connection string.</div>
                    </div>
                  ) : (
                    <div className="grid grid-2">
                      <div className="field">
                        <label className="field-label" htmlFor="neon-host">Host</label>
                        <input id="neon-host" className="input mono" value={host} onChange={(e) => setHost(e.target.value)} placeholder="ep-xxx.ap-southeast-1.aws.neon.tech" autoComplete="off" />
                      </div>
                      <div className="field">
                        <label className="field-label" htmlFor="neon-db">Database</label>
                        <input id="neon-db" className="input mono" value={database} onChange={(e) => setDatabase(e.target.value)} placeholder="neondb" autoComplete="off" />
                      </div>
                      <div className="field">
                        <label className="field-label" htmlFor="neon-user">User</label>
                        <input id="neon-user" className="input mono" value={user} onChange={(e) => setUser(e.target.value)} placeholder="neondb_owner" autoComplete="off" />
                      </div>
                      <div className="field">
                        <label className="field-label" htmlFor="neon-pass">Password</label>
                        <input id="neon-pass" className="input mono" type="password" value={password} onChange={(e) => setPassword(e.target.value)} placeholder="your Neon password" autoComplete="off" />
                      </div>
                    </div>
                  )}

                  <div className="tiny faint" style={{ marginBottom: 12, lineHeight: 1.5 }}>
                    The address is stored in <span className="mono">{status?.config_file}</span> with owner-only permissions. It never goes in logs.
                  </div>

                  <label className="row gap-8" style={{ marginBottom: 12, cursor: "pointer" }}>
                    <input type="checkbox" checked={copyLocal} onChange={(e) => setCopyLocal(e.target.checked)} />
                    <span className="small">Copy my local data into Neon (only into an empty database)</span>
                  </label>

                  {tested && (
                    <div className="small" style={{ marginBottom: 12, color: tested.ok ? "var(--ok, var(--text))" : "var(--danger)", lineHeight: 1.5 }}>
                      {tested.ok
                        ? `Connection OK in ${tested.latency_ms} ms${tested.version ? ` · ${String(tested.version).slice(0, 60)}` : ""}`
                        : `Connection failed: ${tested.error}`}
                    </div>
                  )}

                  <div className="row gap-8 wrap">
                    <button className="btn" onClick={testNeon} disabled={busy}>
                      {busy ? <span className="spinner" /> : <RefreshCw size={13} />} Test connection
                    </button>
                    <button className="btn btn-primary" onClick={useNeon} disabled={busy || !neonUrl}>
                      {busy ? <span className="spinner" /> : <Cloud size={13} />} Use Neon
                    </button>
                  </div>
                </div>
              )}

              <div className="card mt-16" style={{ borderColor: "color-mix(in srgb, var(--warn) 30%, var(--border))" }}>
                <div className="row gap-8" style={{ marginBottom: 6 }}>
                  <AlertTriangle size={14} style={{ color: "var(--warn)" }} />
                  <span className="strong small">Restart needed</span>
                </div>
                <div className="small muted" style={{ lineHeight: 1.6 }}>
                  A new choice applies after you restart LOOP. The local file stays on disk when you use Neon, so no data is deleted.
                  API keys and OAuth tokens are in the encrypted vault on this computer and are not copied to Neon.
                </div>
              </div>
            </>
          )}
        </div>
      </div>
    </>
  );
}
