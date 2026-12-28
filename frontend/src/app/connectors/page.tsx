"use client";

import React, { useCallback, useEffect, useState } from "react";
import {
  Plug, Plus, KeyRound, ExternalLink, Play, RefreshCw, Trash2, CheckCircle2,
  XCircle, Clock, ShieldAlert, FolderOpen, Mail, HardDrive, History,
  Copy, Check, Eye, EyeOff, Globe, X, Server, Terminal, Wrench,
  GitBranch, CalendarDays, FileSpreadsheet, ListTodo, Briefcase, Send, MessageSquare, StickyNote,
} from "lucide-react";
import { api, relTime } from "@/lib/api";
import { useApp } from "@/lib/store";
import Icon from "@/components/Icon";

const ICONS: Record<string, React.ReactNode> = {
  "google-drive": <HardDrive size={16} />,
  gmail: <Mail size={16} />,
  "google-calendar": <CalendarDays size={16} />,
  "google-sheets": <FileSpreadsheet size={16} />,
  "local-fs": <FolderOpen size={16} />,
  "custom-api": <Globe size={16} />,
  slack: <MessageSquare size={16} />,
  discord: <Send size={16} />,
  notion: <StickyNote size={16} />,
  github: <GitBranch size={16} />,
  linear: <ListTodo size={16} />,
  jira: <Briefcase size={16} />,
  telegram: <Send size={16} />,
};

const AUTH_LABELS: Record<string, string> = {
  notion: "Notion integration token",
  github: "GitHub personal access token",
  linear: "Linear API key",
  jira: "Jira API token",
  telegram: "Telegram bot token",
};

const OAUTH_NAMES: Record<string, string> = {
  "google-drive": "Google",
  gmail: "Google",
  "google-calendar": "Google",
  "google-sheets": "Google",
  slack: "Slack",
  discord: "Discord",
};

function oauthProvider(connectorId: string): string {
  return OAUTH_NAMES[connectorId] ?? "provider";
}

// Connector id -> Composio toolkit slug, for the one-click "Authorize" path.
const COMPOSIO_TOOLKIT: Record<string, string> = {
  gmail: "gmail",
  "google-drive": "google_drive",
  "google-calendar": "google_calendar",
  "google-sheets": "google_sheets",
  slack: "slack",
  notion: "notion",
  github: "github",
};

// One browser sign-in through Composio. Shared by the top card and by the
// prebuilt OAuth connectors, so both paths behave the same way. Signing in
// opens the Composio session only: each app still needs its own Connect step.
async function connectComposio(app: any): Promise<boolean> {
  const res = await api<any>("/api/mcp/composio/connect", { method: "POST" });
  if (res.status === "connected") {
    app.toast("Already signed in to Composio. Connect each app you need below.", "ok");
    return true;
  }
  if (res.error) {
    app.toast(res.error, "error");
    return false;
  }
  if (res.authorize_url) window.open(res.authorize_url, "_blank", "noopener");
  app.toast("Finish the sign-in in the browser tab", "ok");
  const started = Date.now();
  while (Date.now() - started < 180_000) {
    await new Promise((r) => setTimeout(r, 2500));
    const st = await api<any>("/api/mcp/oauth/status");
    if (st.status === "connected") {
      app.toast("Signed in to Composio. Now press Connect on Gmail or another app.", "ok");
      return true;
    }
    if (st.status === "error") {
      app.toast(st.error || "Sign-in failed", "error");
      return false;
    }
  }
  app.toast("Sign-in is still pending. Finish it in the browser, then press Test.", "error");
  return false;
}

export default function ConnectorsPage() {
  const app = useApp();
  const [specs, setSpecs] = useState<any[]>([]);
  const [accounts, setAccounts] = useState<any[]>([]);
  const [audit, setAudit] = useState<any[]>([]);
  const [mcpServers, setMcpServers] = useState<any[]>([]);
  const [mcpTools, setMcpTools] = useState<Record<string, any[]>>({});
  const [mcpModal, setMcpModal] = useState(false);
  const [mcpBusy, setMcpBusy] = useState<string | null>(null);
  const [tab, setTab] = useState<"accounts" | "catalog" | "mcp" | "audit">("accounts");
  const [modalSpec, setModalSpec] = useState<any | null>(null);
  const [loading, setLoading] = useState(true);
  const [editing, setEditing] = useState<string | null>(null);
  const [composioBusy, setComposioBusy] = useState(false);
  const [composio, setComposio] = useState<any | null>(null);
  const [appBusy, setAppBusy] = useState<string | null>(null);

  // Real per-app state from Composio — never assumed from the MCP sign-in.
  const loadComposio = useCallback(async () => {
    try {
      setComposio(await api<any>("/api/mcp/composio/apps"));
    } catch (e: any) {
      setComposio({ signed_in: false, apps: [], error: e.message });
    }
  }, []);

  // One browser sign-in for Gmail, Drive, Slack, GitHub… no client ID or key.
  const signInComposio = async () => {
    setComposioBusy(true);
    try {
      const ok = await connectComposio(app);
      if (ok) await loadComposio();
      await load();
    } catch (e: any) {
      app.toast(e.message, "error");
    } finally {
      setComposioBusy(false);
    }
  };

  // Connect one app inside Composio, then wait for Composio to report it active.
  const connectApp = async (row: any) => {
    setAppBusy(row.toolkit);
    try {
      const res = await api<any>(`/api/mcp/composio/apps/${encodeURIComponent(row.toolkit)}/connect`, { method: "POST" });
      if (res.error) {
        app.toast(`${row.label}: ${res.error}`, "error");
        return;
      }
      if (res.redirect_url) window.open(res.redirect_url, "_blank", "noopener");
      app.toast(res.redirect_url ? `Finish the ${row.label} sign-in in the browser tab` : `${row.label} is already connected`, "ok");
      const started = Date.now();
      while (Date.now() - started < 180_000) {
        await new Promise((r) => setTimeout(r, 3000));
        const state = await api<any>("/api/mcp/composio/apps");
        setComposio(state);
        const fresh = (state.apps ?? []).find((a: any) => a.toolkit === row.toolkit);
        if (fresh?.status === "connected") {
          app.toast(`${row.label} connected`, "ok");
          await load();
          return;
        }
      }
      app.toast(`${row.label} is still pending. Finish the browser step, then press Refresh.`, "error");
    } catch (e: any) {
      app.toast(e.message, "error");
    } finally {
      setAppBusy(null);
    }
  };

  const load = useCallback(async () => {
    setLoading(true);
    try {
      const [sp, acc, au, mcp] = await Promise.all([
        api<any[]>("/api/connectors/specs"),
        api<any[]>("/api/connectors/accounts"),
        api<any[]>("/api/connectors/audit?limit=60"),
        api<any[]>("/api/mcp/servers").catch(() => []),
      ]);
      setSpecs(sp);
      setAccounts(acc);
      setAudit(au);
      setMcpServers(mcp);
    } catch (e: any) {
      app.toast(e.message, "error");
    } finally {
      setLoading(false);
    }
  }, [app]);

  const testMcp = async (srv: any) => {
    setMcpBusy(srv.id);
    try {
      const res = await api(`/api/mcp/servers/${srv.id}/test`, { method: "POST" });
      if (res.ok) {
        setMcpTools((m) => ({ ...m, [srv.id]: res.tools ?? [] }));
        app.toast(`MCP server "${srv.name}" connected — ${(res.tools ?? []).length} tool(s)`, "ok");
      } else {
        app.toast(`MCP server "${srv.name}": ${res.error ?? "connection failed"}`, "error");
      }
      await load();
    } catch (e: any) {
      app.toast(e.message, "error");
    } finally {
      setMcpBusy(null);
    }
  };

  const toggleMcp = async (srv: any) => {
    try {
      await api(`/api/mcp/servers/${srv.id}`, { method: "PATCH", json: { enabled: !srv.enabled } });
      await load();
    } catch (e: any) {
      app.toast(e.message, "error");
    }
  };

  const removeMcp = async (srv: any) => {
    if (!confirm(`Delete MCP server "${srv.name}"? Chat agents will no longer be able to call its tools.`)) return;
    try {
      await api(`/api/mcp/servers/${srv.id}`, { method: "DELETE" });
      app.toast("MCP server removed", "ok");
      await load();
    } catch (e: any) {
      app.toast(e.message, "error");
    }
  };

  useEffect(() => {
    load();
    loadComposio();
  }, [load, loadComposio]);

  // Handle OAuth redirect back from Google.
  // The backend exchanges the code, then 303-redirects to the origin that
  // started the flow (this server's GUI in production, or :3000 in dev) with
  // ?oauth=ok or ?oauth=error. Older dev flows that land with ?code=&state= are
  // also handled by exchanging the code client-side (?format=json).
  useEffect(() => {
    const url = new URL(window.location.href);
    const result = url.searchParams.get("oauth");
    if (result) {
      const msg = url.searchParams.get("message") ?? "";
      if (result === "ok") app.toast("Google account connected", "ok");
      else app.toast(msg || "Google authorization failed", "error");
      url.searchParams.delete("oauth");
      url.searchParams.delete("account");
      url.searchParams.delete("message");
      window.history.replaceState({}, "", url.toString());
      load();
      return;
    }
    const code = url.searchParams.get("code");
    const state = url.searchParams.get("state");
    if (code && state) {
      api(`/api/connectors/google/callback?code=${encodeURIComponent(code)}&state=${encodeURIComponent(state)}&format=json`)
        .then(() => {
          app.toast("Google account connected", "ok");
          url.searchParams.delete("code");
          url.searchParams.delete("state");
          window.history.replaceState({}, "", url.toString());
          load();
        })
        .catch((e) => app.toast(e.message, "error"));
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  const removeAccount = async (a: any) => {
    if (!confirm(`Delete connector account "${a.name}"? Tokens stored in the vault will be removed.`)) return;
    try {
      await api(`/api/connectors/accounts/${a.id}`, { method: "DELETE" });
      app.toast("Account deleted", "ok");
      load();
    } catch (e: any) {
      app.toast(e.message, "error");
    }
  };

  const testAccount = async (a: any) => {
    try {
      const res = await api(`/api/connectors/accounts/${a.id}/test`, { method: "POST" });
      app.toast(res.ok ? `${a.name} connection OK` : `${a.name}: ${res.error ?? "connection failed"}`, res.ok ? "ok" : "error");
      load();
    } catch (e: any) {
      app.toast(e.message, "error");
    }
  };

  // Start (or restart) the OAuth loopback flow for any OAuth2 connector account.
  const authorizeAccount = async (a: any) => {
    try {
      const res = await api(`/api/connectors/accounts/${a.id}/auth-url`, {
        method: "POST",
        json: { return_to: window.location.origin },
      });
      window.location.href = res.url;
    } catch (e: any) {
      app.toast(e.message, "error");
    }
  };

  const toggleEnabled = async (a: any) => {
    try {
      await api(`/api/connectors/accounts/${a.id}`, { method: "PATCH", json: { enabled: !a.enabled } });
      load();
    } catch (e: any) {
      app.toast(e.message, "error");
    }
  };

  const specOf = (id: string) => specs.find((s) => s.id === id);

  return (
    <>
      <div className="topbar">
        <div>
          <div className="topbar-title">Connectors</div>
          <div className="topbar-sub">Google (Drive, Gmail, Calendar, Sheets) · Slack · Discord · Notion · GitHub · Linear · Jira · Telegram · Local filesystem · Custom APIs · MCP servers</div>
        </div>
        <div className="row gap-8">
          <button className="btn" onClick={load}><RefreshCw size={13} /> Refresh</button>
          <button className="btn btn-primary" onClick={() => setModalSpec(specs.find((s) => s.id === "custom-api") ?? { id: "custom-api" })}>
            <Plus size={13} /> Add connector
          </button>
        </div>
      </div>

      <div className="workspace">
        <div className="workspace-pad">
          <div className="tabs">
            <button className={`tab ${tab === "accounts" ? "active" : ""}`} onClick={() => setTab("accounts")}>Accounts ({accounts.length})</button>
            <button className={`tab ${tab === "catalog" ? "active" : ""}`} onClick={() => setTab("catalog")}>Available connectors ({specs.length})</button>
            <button className={`tab ${tab === "mcp" ? "active" : ""}`} onClick={() => setTab("mcp")}>MCP servers ({mcpServers.length})</button>
            <button className={`tab ${tab === "audit" ? "active" : ""}`} onClick={() => setTab("audit")}>Audit log ({audit.length})</button>
          </div>

          {tab === "accounts" && (
            <div
              className="card"
              style={{
                marginBottom: 14,
                background: "linear-gradient(135deg, rgba(66,133,244,0.16), rgba(219,68,55,0.12) 45%, rgba(15,157,88,0.14))",
                borderColor: "var(--line-strong)",
              }}
            >
              <div className="row-between wrap gap-12">
                <div className="row gap-12">
                  <div className="empty-icon" style={{ width: 44, height: 44, borderRadius: 16, margin: 0 }}>
                    <Icon icon="logos:composio" size={26} fallback={<Plug size={20} />} />
                  </div>
                  <div>
                    <div className="strong">Composio — one sign-in, 1000+ apps</div>
                    <div className="small muted" style={{ marginTop: 3, lineHeight: 1.55, maxWidth: 600 }}>
                      Sign in once with your browser. Then press Connect on each app you want to use:
                      Gmail, Drive, Slack, GitHub, Notion and more. No client ID, secret or API key.
                    </div>
                  </div>
                </div>
                <div className="row gap-8 wrap">
                  <span className={`badge ${composio?.signed_in ? "badge-ok" : "badge-medium"}`}>
                    {composio?.signed_in ? "signed in" : "not signed in"}
                  </span>
                  <button className="btn btn-primary" onClick={signInComposio} disabled={composioBusy}>
                    {composioBusy ? <span className="spinner" /> : <ExternalLink size={13} />}
                    {composioBusy ? "Waiting for browser…" : composio?.signed_in ? "Reconnect Composio" : "Sign in & connect"}
                  </button>
                </div>
              </div>

              {composio?.error && (
                <div className="tiny" style={{ color: "var(--danger)", marginTop: 10, lineHeight: 1.5 }}>
                  {composio.error}
                </div>
              )}

              {composio?.signed_in && (
                <div className="grid grid-2" style={{ marginTop: 14 }}>
                  {(composio.apps ?? []).map((row: any) => (
                    <div
                      key={row.toolkit}
                      className="row-between wrap gap-8"
                      style={{ padding: "10px 12px", borderRadius: 14, background: "var(--surface-soft)", border: "1px solid var(--line)" }}
                    >
                      <div className="row gap-8">
                        <Icon icon={row.icon} size={18} fallback={<Plug size={16} />} />
                        <div>
                          <div className="small strong">{row.label}</div>
                          <div className="tiny faint">
                            {row.status === "connected"
                              ? (row.accounts ?? []).map((a: any) => a.email || a.id).filter(Boolean).join(", ") || "connected"
                              : row.status === "pending" ? "sign-in not finished"
                              : row.status === "failed" ? "connection failed"
                              : "not connected"}
                          </div>
                        </div>
                      </div>
                      <div className="row gap-4">
                        <span className={`badge tiny ${row.status === "connected" ? "badge-ok" : row.status === "failed" ? "badge-danger" : "badge-medium"}`}>
                          {row.status === "connected" ? <CheckCircle2 size={10} /> : row.status === "failed" ? <XCircle size={10} /> : <Clock size={10} />}
                          {row.status}
                        </span>
                        <button
                          className="btn btn-sm"
                          onClick={() => connectApp(row)}
                          disabled={appBusy === row.toolkit || row.status === "connected"}
                        >
                          {appBusy === row.toolkit ? <span className="spinner" /> : <ExternalLink size={11} />}
                          {row.status === "connected" ? "Connected" : row.status === "pending" ? "Open link" : "Connect"}
                        </button>
                      </div>
                    </div>
                  ))}
                </div>
              )}
            </div>
          )}

          {tab === "accounts" && (
            loading ? (
              <div className="row gap-8 muted small"><span className="spinner" /> Loading…</div>
            ) : accounts.length === 0 ? (
              <div className="empty-state">
                <div className="empty-icon"><Plug size={20} /></div>
                <div className="strong" style={{ color: "var(--text)" }}>No connectors configured</div>
                <div className="small mt-8">
                  {composio?.signed_in
                    ? "No local connector accounts. The Composio apps above are used through the MCP server."
                    : "Use “Sign in & connect” above, then press Connect on Gmail or another app. Connected apps appear here."}
                </div>
                <button className="btn btn-primary mt-16" onClick={() => setModalSpec(specs.find((s) => s.id === "custom-api") ?? { id: "custom-api" })}><Plus size={13} /> Add connector</button>
              </div>
            ) : (
              <div className="grid grid-2">
                {accounts.map((a) => (
                  <div key={a.id} className="card">
                    <div className="row-between" style={{ marginBottom: 10 }}>
                      <div className="row gap-8">
                        <div className="empty-icon" style={{ width: 36, height: 36, borderRadius: 14, margin: 0 }}>
                          <Icon icon={specOf(a.connector_id)?.icon ?? a.connector_id} size={16} fallback={<Plug size={16} />} />
                        </div>
                        <div>
                          <div className="strong" style={{ fontSize: 14 }}>{a.name}</div>
                          <div className="tiny faint mono">{a.connector_id}</div>
                        </div>
                      </div>
                      <span className={`badge ${a.status === "connected" ? "badge-ok" : a.status === "error" ? "badge-danger" : "badge-medium"}`}>
                        {a.status}
                      </span>
                    </div>

                    {a.last_error && <div className="tiny" style={{ color: "var(--danger)", marginBottom: 8 }}>{a.last_error}</div>}

                    <div className="row wrap gap-4" style={{ marginBottom: 10 }}>
                      <span className="badge tiny"><KeyRound size={10} /> {a.has_secret ? "secret stored" : "no secret"}</span>
                      {a.config?.client_id && <span className="badge tiny mono truncate" style={{ maxWidth: 160 }}>id …{String(a.config.client_id).slice(-8)}</span>}
                      {a.config?.base_url && <span className="badge tiny mono truncate" style={{ maxWidth: 220 }}>{a.config.base_url}</span>}
                      {a.enabled ? <span className="badge tiny badge-ok">enabled</span> : <span className="badge tiny">disabled</span>}
                    </div>

                    <div className="row wrap gap-4">
                      {specOf(a.connector_id)?.auth_type === "oauth2" && (
                        <button className="btn btn-sm btn-primary" onClick={() => authorizeAccount(a)}>
                          <ExternalLink size={11} /> {a.status === "connected" ? "Reconnect" : `Authorize with ${oauthProvider(a.connector_id)}`}
                        </button>
                      )}
                      <button className="btn btn-sm" onClick={() => testAccount(a)}><Play size={11} /> Test</button>
                      {a.connector_id !== "local-fs" && (
                        <button className="btn btn-sm" onClick={() => setEditing(a.id)}><KeyRound size={11} /> Credentials</button>
                      )}
                      <button className="btn btn-sm" onClick={() => toggleEnabled(a)}>{a.enabled ? "Disable" : "Enable"}</button>
                      <button type="button" className="icon-btn icon-btn-sm" style={{ color: "var(--error)", marginLeft: "auto" }} aria-label={`Delete connector account ${a.name}`} title="Delete account" onClick={() => removeAccount(a)}>
                        <Trash2 size={14} />
                      </button>
                    </div>

                    {editing === a.id && <AccountCredentials account={a} spec={specOf(a.connector_id)} onDone={() => { setEditing(null); load(); }} />}
                    <AccountActions account={a} spec={specOf(a.connector_id)} onDone={load} />
                  </div>
                ))}
              </div>
            )
          )}

          {tab === "catalog" && (
            <div className="grid grid-2">
              {specs.map((s) => (
                <div key={s.id} className="card">
                  <div className="row-between" style={{ marginBottom: 8 }}>
                    <div className="row gap-8">
                      <div className="empty-icon" style={{ width: 36, height: 36, borderRadius: 14, margin: 0 }}>
                        <Icon icon={s.icon ?? s.id} size={16} fallback={<Plug size={16} />} />
                      </div>
                      <div>
                        <div className="strong">{s.name}</div>
                        <div className="tiny faint mono">{s.id} · {s.auth_type}</div>
                      </div>
                    </div>
                    <button className="btn btn-sm btn-primary" onClick={() => setModalSpec(s)}><Plus size={11} /> Configure</button>
                  </div>
                  <div className="muted small" style={{ lineHeight: 1.55, marginBottom: 9 }}>{s.description}</div>
                  {s.setup_help && <div className="tiny faint" style={{ lineHeight: 1.5, marginBottom: 9 }}>{s.setup_help}</div>}
                  {s.scopes?.length > 0 && (
                    <div style={{ marginBottom: 8 }}>
                      <div className="tiny faint" style={{ marginBottom: 3 }}>SCOPES</div>
                      <div className="row wrap gap-4">
                        {s.scopes.map((sc: string) => (
                          <span key={sc} className="badge tiny mono">{sc.split("/").pop()}</span>
                        ))}
                      </div>
                    </div>
                  )}
                  <div className="tiny faint" style={{ marginBottom: 3 }}>ACTIONS</div>
                  <div className="row wrap gap-4">
                    {(s.actions ?? []).map((ac: any) => (
                      <span key={ac.id} className={`badge tiny ${ac.requires_approval ? "badge-medium" : ""}`}>
                        {ac.requires_approval && <ShieldAlert size={9} />} {ac.id}
                      </span>
                    ))}
                  </div>
                </div>
              ))}
            </div>
          )}

          {tab === "mcp" && (
            <>
              <div className="card" style={{ marginBottom: 14, background: "var(--surface-soft)" }}>
                <div className="row-between wrap gap-12">
                  <div>
                    <div className="strong">Model Context Protocol servers</div>
                    <div className="muted small" style={{ marginTop: 3, lineHeight: 1.55 }}>
                      Servers added here are shared with the CLI (<span className="mono">/mcp</span>) and exposed to chat agents through the{" "}
                      <span className="mono">mcp_list_tools</span> / <span className="mono">mcp_call_tool</span> tools.
                    </div>
                  </div>
                  <button className="btn btn-primary" onClick={() => setMcpModal(true)}><Plus size={13} /> Add MCP server</button>
                </div>
              </div>
              {mcpServers.length === 0 ? (
                <div className="empty-state">
                  <div className="empty-icon"><Server size={20} /></div>
                  <div className="strong" style={{ color: "var(--text)" }}>No MCP servers configured</div>
                  <div className="small mt-8">Connect a stdio command (e.g. <span className="mono">npx -y @modelcontextprotocol/server-filesystem /path</span>) or a streamable HTTP/SSE endpoint.</div>
                  <button className="btn btn-primary mt-16" onClick={() => setMcpModal(true)}><Plus size={13} /> Add MCP server</button>
                </div>
              ) : (
                <div className="grid grid-2">
                  {mcpServers.map((srv) => {
                    const tools = mcpTools[srv.id];
                    const target = srv.transport === "stdio"
                      ? [srv.command, ...(srv.args ?? [])].join(" ")
                      : srv.url;
                    const status = srv.last_status || "unknown";
                    return (
                      <div key={srv.id} className="card">
                        <div className="row-between" style={{ marginBottom: 10 }}>
                          <div className="row gap-8">
                            <div className="empty-icon" style={{ width: 36, height: 36, borderRadius: 14, margin: 0 }}>
                              {srv.transport === "stdio" ? <Terminal size={16} /> : <Server size={16} />}
                            </div>
                            <div>
                              <div className="strong" style={{ fontSize: 14 }}>{srv.name}</div>
                              <div className="tiny faint mono">{srv.transport} · {(srv.id ?? "").slice(0, 8)}</div>
                            </div>
                          </div>
                          <span className={`badge ${!srv.enabled ? "" : status === "ok" ? "badge-ok" : status === "error" ? "badge-danger" : "badge-medium"}`}>
                            {!srv.enabled ? "disabled" : status}
                          </span>
                        </div>
                        <div className="mono tiny muted" style={{ background: "var(--surface-soft)", border: "1px solid var(--line)", borderRadius: 10, padding: "7px 9px", marginBottom: 9, overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }} title={target}>
                          {target || "—"}
                        </div>
                        {srv.last_error && <div className="tiny" style={{ color: "var(--danger)", marginBottom: 8 }}>{srv.last_error}</div>}
                        <div className="row wrap gap-4" style={{ marginBottom: 10 }}>
                          <span className="badge tiny"><Wrench size={10} /> {srv.tool_count ?? 0} tools</span>
                          {srv.cwd && <span className="badge tiny mono truncate" style={{ maxWidth: 180 }}>cwd {srv.cwd}</span>}
                          {Object.keys(srv.headers ?? {}).length > 0 && <span className="badge tiny">{Object.keys(srv.headers).length} header(s)</span>}
                          {Object.keys(srv.env ?? {}).length > 0 && <span className="badge tiny">{Object.keys(srv.env).length} env var(s)</span>}
                        </div>
                        {tools && tools.length > 0 && (
                          <div className="row wrap gap-4" style={{ marginBottom: 10 }}>
                            {tools.slice(0, 12).map((t: any) => (
                              <span key={t.name} className="badge tiny mono" title={t.description || ""}>{t.name}</span>
                            ))}
                          </div>
                        )}
                        <div className="row wrap gap-4">
                          <button className="btn btn-sm" onClick={() => testMcp(srv)} disabled={mcpBusy === srv.id}>
                            {mcpBusy === srv.id ? <span className="spinner" /> : <Play size={11} />} Test
                          </button>
                          <button className="btn btn-sm" onClick={() => toggleMcp(srv)}>{srv.enabled ? "Disable" : "Enable"}</button>
                          <button type="button" className="icon-btn icon-btn-sm" style={{ color: "var(--error)", marginLeft: "auto" }} aria-label={`Delete MCP server ${srv.name}`} title="Delete server" onClick={() => removeMcp(srv)}>
                            <Trash2 size={14} />
                          </button>
                        </div>
                      </div>
                    );
                  })}
                </div>
              )}
            </>
          )}

          {tab === "audit" && (
            audit.length === 0 ? (
              <div className="empty-state"><div className="empty-icon"><History size={20} /></div><div className="muted">No connector activity yet.</div></div>
            ) : (
              <div className="card" style={{ padding: 0, overflow: "hidden" }}>
                <table className="table">
                  <thead><tr><th>Time</th><th>Connector</th><th>Action</th><th>Detail</th><th>Result</th></tr></thead>
                  <tbody>
                    {audit.map((r) => (
                      <tr key={r.id}>
                        <td className="tiny muted" style={{ whiteSpace: "nowrap" }}>{relTime(r.created_at)}</td>
                        <td className="mono tiny">{r.connector_id}</td>
                        <td className="small strong">{r.action}</td>
                        <td className="mono tiny muted truncate" style={{ maxWidth: 280 }}>{JSON.stringify(r.detail)}</td>
                        <td>{r.ok ? <span className="badge badge-ok">ok</span> : <span className="badge badge-danger">failed</span>}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )
          )}
        </div>
      </div>

      {modalSpec && (
        <AddConnectorModal
          spec={modalSpec}
          specs={specs}
          onClose={() => setModalSpec(null)}
          onCreated={() => {
            setModalSpec(null);
            load();
          }}
        />
      )}

      {mcpModal && (
        <AddMcpModal
          onClose={() => setMcpModal(false)}
          onCreated={() => {
            setMcpModal(false);
            setTab("mcp");
            load();
          }}
        />
      )}
    </>
  );
}

function parseArgsInput(raw: string): string[] {
  const text = raw.trim();
  if (!text) return [];
  if (text.startsWith("[")) {
    try {
      const parsed = JSON.parse(text);
      if (Array.isArray(parsed)) return parsed.map(String);
    } catch {}
  }
  return text.match(/(?:[^\s"]+|"[^"]*")+/g)?.map((s) => s.replace(/^"|"$/g, "")) ?? [];
}

function parsePairsInput(raw: string): Record<string, string> {
  const text = raw.trim();
  if (!text) return {};
  try {
    const parsed = JSON.parse(text);
    if (parsed && typeof parsed === "object" && !Array.isArray(parsed)) {
      return Object.fromEntries(Object.entries(parsed).map(([k, v]) => [k, String(v)]));
    }
  } catch {}
  const out: Record<string, string> = {};
  for (const line of text.split(/[\n,]+/)) {
    const part = line.trim();
    if (!part) continue;
    const idx = part.indexOf("=");
    if (idx > 0) out[part.slice(0, idx).trim()] = part.slice(idx + 1).trim();
  }
  return out;
}

const MCP_PRESET_FALLBACK = [
  { id: "composio", name: "Composio (1000+ apps)", url: "https://connect.composio.dev/mcp", header: "x-consumer-api-key", hint: "Paste your Composio consumer key (starts with ck_)." },
  { id: "context7", name: "Context7 (library docs)", url: "https://mcp.context7.com/mcp", header: "CONTEXT7_API_KEY", hint: "Optional: paste your Context7 API key." },
];

function AddMcpModal({ onClose, onCreated }: { onClose: () => void; onCreated: () => void }) {
  const app = useApp();
  const [presets, setPresets] = useState<any[]>(MCP_PRESET_FALLBACK);
  const [mode, setMode] = useState("composio");
  const [name, setName] = useState("composio");
  const [transport, setTransport] = useState<"stdio" | "http" | "sse">("stdio");
  const [command, setCommand] = useState("");
  const [args, setArgs] = useState("");
  const [cwd, setCwd] = useState("");
  const [url, setUrl] = useState("https://connect.composio.dev/mcp");
  const [headers, setHeaders] = useState("");
  const [key, setKey] = useState("");
  const [showKey, setShowKey] = useState(false);
  const [env, setEnv] = useState("");
  const [enabled, setEnabled] = useState(true);
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    api<any>("/api/quick/presets")
      .then((p) => { if (p?.mcp?.length) setPresets(p.mcp); })
      .catch(() => {});
  }, []);

  const isQuick = mode !== "stdio" && mode !== "advanced";
  const preset = presets.find((p) => p.id === mode);
  const applyMode = (value: string) => {
    setMode(value);
    const p = presets.find((x) => x.id === value);
    const presetNames = presets.map((x) => x.id);
    if (p) {
      setUrl(p.url);
      if (!name.trim() || presetNames.includes(name.trim())) setName(p.id);
    } else if (value === "url") {
      setUrl("");
      if (!name.trim() || presetNames.includes(name.trim())) setName("");
    }
  };

  const create = async () => {
    if (isQuick) {
      if (mode === "composio" && !key.trim()) {
        setBusy(true);
        try {
          const res = await api<any>("/api/mcp/composio/connect", { method: "POST" });
          if (res.authorize_url) window.open(res.authorize_url, "_blank", "noopener");
          if (res.error) app.toast(res.error, "error");
          else app.toast(res.status === "connected" ? "Composio connected" : "Finish the sign-in in the browser tab", "ok");
          onCreated();
        } catch (e: any) {
          app.toast(e.message, "error");
        } finally {
          setBusy(false);
        }
        return;
      }
      if (!url.trim()) return app.toast("Server URL is required", "error");
      setBusy(true);
      try {
        const res = await api<any>("/api/quick/connect", {
          method: "POST",
          json: { url: url.trim(), key: key.trim(), name: name.trim(), header: preset?.header ?? "", transport: mode === "sse" ? "sse" : "" },
        });
        const label = res.server?.name || name.trim() || "MCP";
        if (res.kind === "mcp") {
          if (res.ok) app.toast(`MCP "${label}" connected — ${(res.tools ?? []).length} tool(s)`, "ok");
          else app.toast(`MCP "${label}" saved, but connection failed: ${res.error || "check URL/key"}`, res.ok ? "ok" : "error");
        } else {
          app.toast(res.ok ? `Connector "${label}" connected` : `Connector "${label}" saved — connection failed: ${res.error || "check URL/key"}`, res.ok ? "ok" : "error");
        }
        onCreated();
      } catch (e: any) {
        app.toast(e.message, "error");
      } finally {
        setBusy(false);
      }
      return;
    }
    if (!name.trim()) return app.toast("Server name is required", "error");
    if (transport === "stdio" && !command.trim()) return app.toast("Command is required for stdio servers", "error");
    if (transport !== "stdio" && !url.trim()) return app.toast("URL is required for HTTP/SSE servers", "error");
    setBusy(true);
    try {
      const payload = {
        name: name.trim(),
        transport,
        command: transport === "stdio" ? command.trim() : "",
        args: transport === "stdio" ? parseArgsInput(args) : [],
        cwd: transport === "stdio" ? cwd.trim() : "",
        url: transport === "stdio" ? "" : url.trim(),
        headers: transport === "stdio" ? {} : parsePairsInput(headers),
        env: transport === "stdio" ? parsePairsInput(env) : {},
        enabled,
      };
      const created = await api("/api/mcp/servers", { method: "POST", json: payload });
      app.toast(`MCP server "${created.name}" added`, "ok");
      onCreated();
    } catch (e: any) {
      app.toast(e.message, "error");
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="modal-backdrop" onClick={onClose}>
      <div className="modal" style={{ maxWidth: 560 }} onClick={(e) => e.stopPropagation()}>
        <div className="modal-title">
          <span className="row gap-8"><Server size={18} /> Add MCP server</span>
          <button type="button" className="icon-btn icon-btn-sm" aria-label="Close add MCP server dialog" onClick={onClose}><X size={16} /></button>
        </div>
        <div className="field">
          <label className="field-label" htmlFor="mcp-preset">Preset</label>
          <select id="mcp-preset" className="select" value={mode} onChange={(e) => applyMode(e.target.value)}>
            {presets.map((p) => <option key={p.id} value={p.id}>{p.name}</option>)}
            <option value="url">Custom URL + key</option>
            <option value="stdio">stdio command (local process)</option>
            <option value="advanced">Advanced (custom transport / headers)</option>
          </select>
        </div>
        <div className="field">
          <label className="field-label" htmlFor="mcp-name">Server name</label>
          <input id="mcp-name" className="input" value={name} onChange={(e) => setName(e.target.value)} placeholder="e.g. composio or filesystem" />
        </div>
        {isQuick && (
          <>
            <div className="field">
              <label className="field-label" htmlFor="mcp-url">Server URL</label>
              <input id="mcp-url" className="input mono" value={url} onChange={(e) => setUrl(e.target.value)} placeholder="https://connect.composio.dev/mcp" />
            </div>
            {mode === "composio" ? (
              <div className="card" style={{ padding: 12, background: "var(--surface-soft)" }}>
                <div className="small muted" style={{ lineHeight: 1.6 }}>
                  No key needed. Press “Connect & fetch tools”: LOOP opens the Composio page where you sign in with your own account.
                </div>
              </div>
            ) : (
            <div className="field">
              <label className="field-label" htmlFor="mcp-key">API key / token</label>
              <div className="row gap-4">
                <input id="mcp-key" className="input mono grow" type={showKey ? "text" : "password"} value={key} onChange={(e) => setKey(e.target.value)} placeholder="ck_…" autoComplete="off" />
                <button type="button" className="icon-btn icon-btn-sm" aria-label={showKey ? "Hide API key" : "Show API key"} title={showKey ? "Hide" : "Show"} onClick={() => setShowKey((v) => !v)}>{showKey ? <EyeOff size={14} /> : <Eye size={14} />}</button>
              </div>
              <div className="tiny faint" style={{ marginTop: 3 }}>{preset?.hint ?? "An MCP URL with /mcp or /sse becomes a remote MCP server. The auth header is detected from the host."}</div>
            </div>
            )}
          </>
        )}
        {!isQuick && (
        <>
        <div className="field">
          <label className="field-label" htmlFor="mcp-transport">Transport</label>
          <select id="mcp-transport" className="select" value={transport} onChange={(e) => setTransport(e.target.value as any)}>
            <option value="stdio">stdio (local command)</option>
            <option value="http">Streamable HTTP</option>
            <option value="sse">SSE (server-sent events)</option>
          </select>
        </div>
        {transport === "stdio" ? (
          <>
            <div className="field">
              <label className="field-label" htmlFor="mcp-command">Command</label>
              <input id="mcp-command" className="input mono" value={command} onChange={(e) => setCommand(e.target.value)} placeholder="npx" />
            </div>
            <div className="field">
              <label className="field-label" htmlFor="mcp-args">Arguments</label>
              <input id="mcp-args" className="input mono" value={args} onChange={(e) => setArgs(e.target.value)} placeholder="-y @modelcontextprotocol/server-filesystem C:\projects" />
              <div className="tiny faint" style={{ marginTop: 3 }}>Space-separated, quoted values, or a JSON array.</div>
            </div>
            <div className="field">
              <label className="field-label" htmlFor="mcp-cwd">Working directory (optional)</label>
              <input id="mcp-cwd" className="input mono" value={cwd} onChange={(e) => setCwd(e.target.value)} placeholder="C:\path\to\folder" />
            </div>
            <div className="field">
              <label className="field-label" htmlFor="mcp-env">Environment variables (optional)</label>
              <textarea id="mcp-env" className="input mono" rows={2} value={env} onChange={(e) => setEnv(e.target.value)} placeholder="KEY=value (one per line)" style={{ height: "auto", minHeight: 62, paddingTop: 8 }} />
            </div>
          </>
        ) : (
          <>
            <div className="field">
              <label className="field-label" htmlFor="mcp-url">Server URL</label>
              <input id="mcp-url" className="input mono" value={url} onChange={(e) => setUrl(e.target.value)} placeholder="https://example.com/mcp" />
            </div>
            <div className="field">
              <label className="field-label" htmlFor="mcp-headers">Headers (optional)</label>
              <textarea id="mcp-headers" className="input mono" rows={2} value={headers} onChange={(e) => setHeaders(e.target.value)} placeholder="Authorization=Bearer … (one per line)" style={{ height: "auto", minHeight: 62, paddingTop: 8 }} />
            </div>
          </>
        )}
        </>
        )}
        <label className="row gap-8" style={{ marginBottom: 14, cursor: "pointer" }}>
          <input type="checkbox" checked={enabled} onChange={(e) => setEnabled(e.target.checked)} />
          <span className="small">Enabled (available to chat agents and the CLI)</span>
        </label>
        <div className="row gap-8">
          <button className="btn btn-primary" onClick={create} disabled={busy}>
            {busy ? <span className="spinner" /> : <Plus size={13} />} {isQuick ? "Connect & fetch tools" : "Add server"}
          </button>
          <button className="btn" onClick={onClose}>Cancel</button>
        </div>
      </div>
    </div>
  );
}

function AddConnectorModal({ spec, specs, onClose, onCreated }: { spec: any; specs: any[]; onClose: () => void; onCreated: () => void }) {
  const app = useApp();
  const [connectorId, setConnectorId] = useState(spec?.id ?? "");
  const [name, setName] = useState(spec?.name ?? "");
  const [clientId, setClientId] = useState("");
  const [clientSecret, setClientSecret] = useState("");
  const [showSecret, setShowSecret] = useState(false);
  const [busy, setBusy] = useState(false);
  const [created, setCreated] = useState<any | null>(null);
  const [baseUrl, setBaseUrl] = useState("");
  const [jiraEmail, setJiraEmail] = useState("");
  const [authType, setAuthType] = useState("bearer");
  const [authHeader, setAuthHeader] = useState("");
  const [testPath, setTestPath] = useState("");
  const [quick, setQuick] = useState(!spec?.id || spec.id === "custom-api");
  const chosen = specs.find((s) => s.id === connectorId) ?? spec;
  const isOAuth = chosen?.auth_type === "oauth2";
  const isCustomApi = chosen?.id === "custom-api";
  const isJira = chosen?.id === "jira";
  const isApiKey = chosen?.auth_type === "api_key" && !isCustomApi;
  const isNone = chosen?.auth_type === "none" || !chosen?.auth_type;
  const provider = oauthProvider(connectorId);
  const callbackPath = provider === "Google"
    ? "/api/connectors/google/callback"
    : provider === "Slack"
      ? "/api/connectors/slack/callback"
      : "/api/connectors/discord/callback";

  const quickConnect = async () => {
    if (!baseUrl.trim()) return app.toast("Base URL is required", "error");
    setBusy(true);
    try {
      const res = await api<any>("/api/quick/connect", {
        method: "POST",
        json: { url: baseUrl.trim(), key: clientSecret.trim(), name: name.trim() },
      });
      const label = res.kind === "mcp" ? (res.server?.name || name || "MCP") : (res.account?.name || name || "connector");
      if (res.kind === "mcp") {
        if (res.ok) app.toast(`MCP "${label}" connected — ${(res.tools ?? []).length} tool(s)`, "ok");
        else app.toast(`MCP "${label}" saved, but connection failed: ${res.error || "check URL/key"}`, res.ok ? "ok" : "error");
      } else {
        app.toast(res.ok ? `Connector "${label}" connected` : `Connector "${label}" saved, but test failed: ${res.error || "check URL/key"}`, res.ok ? "ok" : "error");
      }
      onCreated();
    } catch (e: any) {
      app.toast(e.message, "error");
    } finally {
      setBusy(false);
    }
  };

  const create = async () => {
    if (!connectorId) return app.toast("Select a connector", "error");
    // OAuth connectors need no client id: sign in with the browser instead.
    if (isOAuth && !clientId.trim()) {
      setBusy(true);
      try {
        const signed = await connectComposio(app);
        const toolkit = COMPOSIO_TOOLKIT[connectorId];
        if (signed && toolkit) {
          // The MCP sign-in alone does not connect the app: ask Composio for
          // the real link, then let the status badge show the truth.
          const res = await api<any>(`/api/mcp/composio/apps/${toolkit}/connect`, { method: "POST" });
          if (res.redirect_url) window.open(res.redirect_url, "_blank", "noopener");
          if (res.error) app.toast(`${chosen?.name}: ${res.error}`, "error");
          else app.toast(`Finish the ${chosen?.name} sign-in in the browser tab`, "ok");
        }
        onCreated();
      } catch (e: any) {
        app.toast(e.message, "error");
      } finally {
        setBusy(false);
      }
      return;
    }
    if (isCustomApi && !baseUrl.trim()) return app.toast("Base URL is required", "error");
    if (isJira && !baseUrl.trim()) return app.toast("Jira site URL is required", "error");
    if (isJira && !jiraEmail.trim()) return app.toast("Atlassian account email is required", "error");
    setBusy(true);
    try {
      let config: Record<string, any> = {};
      if (isCustomApi) {
        config = { base_url: baseUrl.trim().replace(/\/+$/, ""), auth_type: authType, auth_header: authHeader, test_path: testPath };
      } else if (isJira) {
        config = { base_url: baseUrl.trim().replace(/\/+$/, ""), email: jiraEmail.trim() };
      } else if (isOAuth) {
        config = { client_id: clientId.trim() };
      }
      const res = await api("/api/connectors/accounts", {
        method: "POST",
        json: {
          connector_id: connectorId,
          name: name || chosen?.name || connectorId,
          config,
          client_secret: clientSecret || undefined,
        },
      });
      if (isOAuth) {
        setCreated(res);
        app.toast("Account created — authorize to finish connecting", "ok");
        return;
      }
      app.toast("Connector account created", "ok");
      if (isCustomApi) {
        try {
          const t = await api(`/api/connectors/accounts/${res.id}/test`, { method: "POST" });
          app.toast(t.ok ? "Custom connector created and connected" : `Created, but connection test failed: ${t.error ?? "no response"}`, t.ok ? "ok" : "error");
        } catch {
          app.toast("Custom connector created", "ok");
        }
      } else if (isApiKey) {
        try {
          const t = await api(`/api/connectors/accounts/${res.id}/test`, { method: "POST" });
          app.toast(t.ok ? `${chosen?.name} connected` : `Created, but connection test failed: ${t.error ?? "check your token"}`, t.ok ? "ok" : "error");
        } catch {
          // ignore test failure; account still exists
        }
      }
      onCreated();
    } catch (e: any) {
      app.toast(e.message, "error");
    } finally {
      setBusy(false);
    }
  };

  const authorize = async () => {
    if (!created) return;
    try {
      const res = await api(`/api/connectors/accounts/${created.id}/auth-url`, {
        method: "POST",
        json: { return_to: window.location.origin },
      });
      window.location.href = res.url;
    } catch (e: any) {
      app.toast(e.message, "error");
    }
  };

  return (
    <div className="modal-backdrop" onClick={onClose}>
      <div className="modal" style={{ maxWidth: 560 }} onClick={(e) => e.stopPropagation()}>
        <div className="modal-title">
          <span className="row gap-8"><Plug size={18} /> Add connector</span>
          <button type="button" className="icon-btn icon-btn-sm" aria-label="Close add connector dialog" onClick={onClose}><X size={16} /></button>
        </div>

        {!created ? (
          <>
            <div className="field">
              <label className="field-label">Add method</label>
              <select className="select" value={quick ? "quick" : "preset"} onChange={(e) => setQuick(e.target.value === "quick")}>
                <option value="quick">Quick connect — base URL + key (Composio MCP, REST API…)</option>
                <option value="preset">Built-in connector…</option>
              </select>
            </div>
            {quick ? (
              <>
                <div className="field">
                  <label className="field-label">Base URL</label>
                  <input className="input mono" value={baseUrl} onChange={(e) => setBaseUrl(e.target.value)} placeholder="https://connect.composio.dev/mcp or https://api.example.com" />
                  <div className="tiny faint" style={{ marginTop: 3 }}>A Composio MCP URL + your ck_… key connects 1000+ tools. Any other URL becomes a REST connector.</div>
                </div>
                <div className="field">
                  <label className="field-label">API key / token</label>
                  <div className="row gap-4">
                    <input className="input mono grow" type={showSecret ? "text" : "password"} value={clientSecret} onChange={(e) => setClientSecret(e.target.value)} placeholder="ck_…" autoComplete="off" />
                    <button type="button" className="icon-btn icon-btn-sm" aria-label={showSecret ? "Hide API key" : "Show API key"} title={showSecret ? "Hide" : "Show"} onClick={() => setShowSecret((v) => !v)}>{showSecret ? <EyeOff size={14} /> : <Eye size={14} />}</button>
                  </div>
                  <div className="tiny faint" style={{ marginTop: 3 }}>Stored encrypted in the local vault — never written to the database or logs.</div>
                </div>
                <div className="field">
                  <label className="field-label">Account / server name (optional)</label>
                  <input className="input" value={name} onChange={(e) => setName(e.target.value)} placeholder="e.g. composio" />
                </div>
              </>
            ) : (
            <>
            <div className="field">
              <label className="field-label">Connector type</label>
              <select className="select" value={connectorId} onChange={(e) => { setConnectorId(e.target.value); setName(specs.find((s) => s.id === e.target.value)?.name ?? ""); }}>
                {specs.map((s) => <option key={s.id} value={s.id}>{s.name}</option>)}
              </select>
              {chosen?.description && <div className="tiny faint" style={{ marginTop: 5, lineHeight: 1.5 }}>{chosen.description}</div>}
            </div>
            <div className="field">
              <label className="field-label">Account name</label>
              <input className="input" value={name} onChange={(e) => setName(e.target.value)} placeholder="e.g. Work Drive" />
            </div>
            {isCustomApi && (
              <>
                <div className="field">
                  <label className="field-label">Base URL</label>
                  <input className="input mono" value={baseUrl} onChange={(e) => setBaseUrl(e.target.value)} placeholder="https://api.example.com" />
                  <div className="tiny faint" style={{ marginTop: 3 }}>All requests are made relative to this URL.</div>
                </div>
                <div className="field">
                  <label className="field-label">Authentication</label>
                  <select className="select" value={authType} onChange={(e) => setAuthType(e.target.value)}>
                    <option value="bearer">Bearer token (Authorization: Bearer …)</option>
                    <option value="header">API key header (e.g. X-API-Key)</option>
                    <option value="query">Query parameter (e.g. ?api_key=…)</option>
                    <option value="basic">Basic auth (user:pass)</option>
                    <option value="none">No authentication</option>
                  </select>
                </div>
                {(authType === "header" || authType === "query") && (
                  <div className="field">
                    <label className="field-label">{authType === "header" ? "Header name" : "Query parameter name"}</label>
                    <input className="input mono" value={authHeader} onChange={(e) => setAuthHeader(e.target.value)} placeholder={authType === "header" ? "X-API-Key" : "api_key"} />
                  </div>
                )}
                <div className="field">
                  <label className="field-label">{authType === "basic" ? "Credentials (user:pass)" : "API key / token"}</label>
                  <div className="row gap-4">
                    <input className="input mono grow" type={showSecret ? "text" : "password"} value={clientSecret} onChange={(e) => setClientSecret(e.target.value)} placeholder={authType === "basic" ? "username:password" : "your-secret-key"} />
                    <button type="button" className="icon-btn icon-btn-sm" aria-label={showSecret ? "Hide API key" : "Show API key"} title={showSecret ? "Hide" : "Show"} onClick={() => setShowSecret((v) => !v)}>{showSecret ? <EyeOff size={14} /> : <Eye size={14} />}</button>
                  </div>
                  <div className="tiny faint" style={{ marginTop: 3 }}>Stored encrypted in the local vault — never written to the database or logs.</div>
                </div>
                <div className="field">
                  <label className="field-label">Test path (optional)</label>
                  <input className="input mono" value={testPath} onChange={(e) => setTestPath(e.target.value)} placeholder="/models or /health" />
                  <div className="tiny faint" style={{ marginTop: 3 }}>Requested when testing the connection. Leave empty to test the base URL.</div>
                </div>
              </>
            )}
            {isJira && (
              <>
                <div className="field">
                  <label className="field-label">Jira site URL</label>
                  <input className="input mono" value={baseUrl} onChange={(e) => setBaseUrl(e.target.value)} placeholder="https://your-domain.atlassian.net" />
                </div>
                <div className="field">
                  <label className="field-label">Atlassian account email</label>
                  <input className="input" value={jiraEmail} onChange={(e) => setJiraEmail(e.target.value)} placeholder="you@example.com" />
                </div>
              </>
            )}
            {isApiKey && (
              <>
                {chosen?.setup_help && (
                  <div className="card" style={{ padding: 12, marginBottom: 12, background: "var(--surface-soft)", textAlign: "left" }}>
                    <div className="small muted" style={{ lineHeight: 1.6 }}>{chosen.setup_help}</div>
                  </div>
                )}
                <div className="field">
                  <label className="field-label">{AUTH_LABELS[connectorId] ?? "API key / token"}</label>
                  <div className="row gap-4">
                    <input className="input mono grow" type={showSecret ? "text" : "password"} value={clientSecret} onChange={(e) => setClientSecret(e.target.value)} placeholder="paste your token" />
                    <button type="button" className="icon-btn icon-btn-sm" aria-label={showSecret ? "Hide token" : "Show token"} title={showSecret ? "Hide" : "Show"} onClick={() => setShowSecret((v) => !v)}>{showSecret ? <EyeOff size={14} /> : <Eye size={14} />}</button>
                  </div>
                  <div className="tiny faint" style={{ marginTop: 3 }}>Stored encrypted in the local vault — never written to the database or logs.</div>
                </div>
              </>
            )}
            {isOAuth && (
              <>
                <div className="card" style={{ padding: 12, marginBottom: 12, background: "var(--surface-soft)", textAlign: "left" }}>
                  <div className="strong small">No keys needed</div>
                  <div className="small muted" style={{ lineHeight: 1.6, marginTop: 3 }}>
                    Sign in with your normal {provider} account. LOOP opens the browser and stores the token in the local vault.
                    Only add your own OAuth app if you want your own quota.
                  </div>
                </div>
                <details style={{ marginBottom: 12 }}>
                  <summary className="small muted" style={{ cursor: "pointer" }}>
                    Advanced: use my own {provider} OAuth app
                  </summary>
                  <div className="mono tiny mt-8" style={{ wordBreak: "break-all" }}>Redirect URI: http://127.0.0.1:8765{callbackPath}</div>
                <div className="field">
                  <label className="field-label">OAuth Client ID</label>
                  <input className="input mono" value={clientId} onChange={(e) => setClientId(e.target.value)} placeholder={provider === "Google" ? "…apps.googleusercontent.com" : "client id"} />
                </div>
                <div className="field">
                  <label className="field-label">OAuth Client Secret</label>
                  <div className="row gap-4">
                    <input className="input mono grow" type={showSecret ? "text" : "password"} value={clientSecret} onChange={(e) => setClientSecret(e.target.value)} placeholder={provider === "Google" ? "GOCSPX-…" : "client secret"} />
                    <button type="button" className="icon-btn icon-btn-sm" aria-label={showSecret ? "Hide OAuth client secret" : "Show OAuth client secret"} title={showSecret ? "Hide" : "Show"} onClick={() => setShowSecret((v) => !v)}>{showSecret ? <EyeOff size={14} /> : <Eye size={14} />}</button>
                  </div>
                  <div className="tiny faint" style={{ marginTop: 3 }}>Stored encrypted in the local vault — never written to the database or logs.</div>
                </div>
                </details>
              </>
            )}
            {isNone && chosen?.setup_help && (
              <div className="card" style={{ padding: 12, marginBottom: 12, background: "var(--surface-soft)", textAlign: "left" }}>
                <div className="small muted" style={{ lineHeight: 1.6 }}>{chosen.setup_help}</div>
              </div>
            )}
            </>
            )}
            <div className="row gap-8">
              <button className="btn btn-primary" onClick={quick ? quickConnect : create} disabled={busy}>
                {busy ? <span className="spinner" /> : <Plus size={13} />} {quick ? "Connect & fetch" : isOAuth && !clientId.trim() ? `Sign in with ${provider}` : "Create account"}
              </button>
              <button className="btn" onClick={onClose}>Cancel</button>
            </div>
          </>
        ) : (
          <>
            <div className="card" style={{ padding: 12, marginBottom: 14 }}>
              <div className="row gap-8">
                <CheckCircle2 size={15} style={{ color: "var(--ok)" }} />
                <span className="strong">Account created</span>
              </div>
              <div className="small muted mt-8">Next step: authorize access with {provider} to store OAuth tokens in the vault.</div>
            </div>
            <div className="row gap-8">
              {isOAuth && (
                <button className="btn btn-primary" onClick={authorize}><ExternalLink size={13} /> Authorize with {provider}</button>
              )}
              <button className="btn" onClick={onCreated}>Done</button>
            </div>
          </>
        )}
      </div>
    </div>
  );
}

function AccountCredentials({ account, spec, onDone }: { account: any; spec: any; onDone: () => void }) {
  const app = useApp();
  const isCustomApi = spec?.id === "custom-api";
  const isOAuth = spec?.auth_type === "oauth2";
  const isJira = spec?.id === "jira";
  const provider = oauthProvider(account.connector_id);
  const [clientId, setClientId] = useState(account.config?.client_id ?? "");
  const [baseUrl, setBaseUrl] = useState(account.config?.base_url ?? "");
  const [jiraEmail, setJiraEmail] = useState(account.config?.email ?? "");
  const [authType, setAuthType] = useState(account.config?.auth_type ?? "bearer");
  const [authHeader, setAuthHeader] = useState(account.config?.auth_header ?? "");
  const [testPath, setTestPath] = useState(account.config?.test_path ?? "");
  const [secret, setSecret] = useState("");
  const [busy, setBusy] = useState(false);

  const save = async () => {
    setBusy(true);
    try {
      const { port: _legacyPort, ...rest } = account.config ?? {};
      const config = isCustomApi
        ? { ...rest, base_url: baseUrl.trim().replace(/\/+$/, ""), auth_type: authType, auth_header: authHeader, test_path: testPath }
        : isJira
          ? { ...rest, base_url: baseUrl.trim().replace(/\/+$/, ""), email: jiraEmail.trim() }
          : isOAuth
            ? { ...rest, client_id: clientId.trim() }
            : { ...rest };
      await api(`/api/connectors/accounts/${account.id}`, {
        method: "PATCH",
        json: { config, client_secret: secret || undefined },
      });
      app.toast("Credentials updated", "ok");
      onDone();
    } catch (e: any) {
      app.toast(e.message, "error");
    } finally {
      setBusy(false);
    }
  };

  const secretLabel = isCustomApi
    ? "API key / token"
    : isOAuth
      ? "OAuth Client Secret"
      : (AUTH_LABELS[account.connector_id] ?? "API key / token");
  const secretPlaceholder = isOAuth
    ? (provider === "Google" ? "GOCSPX-…" : "client secret")
    : (isCustomApi ? "new secret" : "new token");

  return (
    <div className="card" style={{ marginTop: 10, background: "var(--surface-soft)", padding: 12 }}>
      {isCustomApi ? (
        <>
          <div className="field">
            <label className="field-label">Base URL</label>
            <input className="input mono" value={baseUrl} onChange={(e) => setBaseUrl(e.target.value)} placeholder="https://api.example.com" />
          </div>
          <div className="field">
            <label className="field-label">Authentication</label>
            <select className="select" value={authType} onChange={(e) => setAuthType(e.target.value)}>
              <option value="bearer">Bearer token</option>
              <option value="header">API key header</option>
              <option value="query">Query parameter</option>
              <option value="basic">Basic auth</option>
              <option value="none">None</option>
            </select>
          </div>
          {(authType === "header" || authType === "query") && (
            <div className="field">
              <label className="field-label">{authType === "header" ? "Header name" : "Query parameter name"}</label>
              <input className="input mono" value={authHeader} onChange={(e) => setAuthHeader(e.target.value)} placeholder={authType === "header" ? "X-API-Key" : "api_key"} />
            </div>
          )}
          <div className="field">
            <label className="field-label">Test path</label>
            <input className="input mono" value={testPath} onChange={(e) => setTestPath(e.target.value)} placeholder="/models" />
          </div>
        </>
      ) : isJira ? (
        <>
          <div className="field">
            <label className="field-label">Jira site URL</label>
            <input className="input mono" value={baseUrl} onChange={(e) => setBaseUrl(e.target.value)} placeholder="https://your-domain.atlassian.net" />
          </div>
          <div className="field">
            <label className="field-label">Atlassian account email</label>
            <input className="input" value={jiraEmail} onChange={(e) => setJiraEmail(e.target.value)} />
          </div>
        </>
      ) : isOAuth ? (
        <div className="field">
          <label className="field-label">OAuth Client ID</label>
          <input className="input mono" value={clientId} onChange={(e) => setClientId(e.target.value)} />
        </div>
      ) : (
        <div className="tiny faint" style={{ marginBottom: 8 }}>No account details beyond the token.</div>
      )}
      <div className="field">
        <label className="field-label">
          {secretLabel} {account.has_secret && <span className="faint">(leave blank to keep current)</span>}
        </label>
        <input className="input mono" type="password" value={secret} onChange={(e) => setSecret(e.target.value)} placeholder={secretPlaceholder} />
      </div>
      <button className="btn btn-sm btn-primary" onClick={save} disabled={busy}>
        {busy ? <span className="spinner" /> : <Check size={12} />} Save credentials
      </button>
    </div>
  );
}

function AccountActions({ account, spec, onDone }: { account: any; spec: any; onDone: () => void }) {
  const app = useApp();
  const [action, setAction] = useState(spec?.actions?.[0]?.id ?? "");
  const [params, setParams] = useState("{}");
  const [busy, setBusy] = useState(false);
  const [result, setResult] = useState<any>(null);
  const [pendingApproval, setPendingApproval] = useState(false);

  const run = async (approved = false) => {
    let parsed: any;
    try {
      parsed = params.trim() ? JSON.parse(params) : {};
    } catch {
      return app.toast("Params must be valid JSON", "error");
    }
    setBusy(true);
    setResult(null);
    try {
      const res = await api(`/api/connectors/accounts/${account.id}/execute`, {
        method: "POST",
        json: { action, params: parsed, approved },
      });
      setResult(res.result);
      setPendingApproval(false);
      app.toast(`${action} succeeded`, "ok");
      onDone();
    } catch (e: any) {
      if (e.status === 202) {
        setPendingApproval(true);
        app.toast(e.message, "info");
      } else {
        app.toast(e.message, "error");
      }
    } finally {
      setBusy(false);
    }
  };

  const specAction = spec?.actions?.find((a: any) => a.id === action);

  if (!spec?.actions?.length) return null;
  if (account.connector_id !== "local-fs" && account.status !== "connected") {
    return <div className="tiny faint mt-8">Connect this account (Test or Authorize) before running actions.</div>;
  }

  return (
    <div style={{ marginTop: 10, paddingTop: 10, borderTop: "1px solid var(--border)" }}>
      <div className="row gap-4 wrap">
        <select className="select" style={{ width: "auto", flex: 1, minWidth: 120, padding: "5px 8px", fontSize: 12 }} value={action} onChange={(e) => { setAction(e.target.value); setPendingApproval(false); }}>
          {spec.actions.map((a: any) => <option key={a.id} value={a.id}>{a.name}</option>)}
        </select>
        <input className="input mono" style={{ flex: 1.4, minWidth: 140, padding: "5px 8px", fontSize: 11.5 }} value={params} onChange={(e) => setParams(e.target.value)} placeholder="{}" />
        <button className="btn btn-sm btn-primary" onClick={() => run(false)} disabled={busy || !action}>
          {busy ? <span className="spinner" /> : <Play size={11} />} Run
        </button>
      </div>
      {specAction?.description && <div className="tiny faint" style={{ marginTop: 5 }}>{specAction.description}{specAction.requires_approval ? " · requires approval" : ""}</div>}
      {pendingApproval && (
        <div className="card" style={{ marginTop: 8, padding: 10, borderColor: "color-mix(in srgb, var(--warn) 45%, var(--border))" }}>
          <div className="row-between gap-8">
            <span className="small" style={{ color: "var(--warn)" }}><ShieldAlert size={12} /> This action modifies external data and needs your approval.</span>
            <button className="btn btn-sm btn-primary" onClick={() => run(true)} disabled={busy}>Approve &amp; run</button>
          </div>
        </div>
      )}
      {result && (
        <pre className="code mt-8" style={{ fontSize: 11, maxHeight: 180, overflow: "auto" }}>{JSON.stringify(result, null, 2)}</pre>
      )}
    </div>
  );
}
