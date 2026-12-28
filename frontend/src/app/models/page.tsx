"use client";

import React, { useCallback, useEffect, useState } from "react";
import {
  Cpu, Plus, KeyRound, Zap, Trash2, RefreshCw, Cloud, HardDrive, Eye, EyeOff,
  CheckCircle2, XCircle, CircleDot, Settings2, X, Save,
} from "lucide-react";
import { api, relTime } from "@/lib/api";
import { useApp } from "@/lib/store";

const TASKS = [
  { key: "chat", label: "General chat" },
  { key: "security_summary", label: "Security summaries" },
  { key: "email_draft", label: "Email drafting" },
  { key: "computer_plan", label: "Computer-use planning" },
];

const EMPTY = {
  name: "", kind: "openai", base_url: "https://api.openai.com/v1", auth_method: "bearer",
  api_format: "openai", default_model: "", api_key: "", is_local: false,
};

export default function ModelsPage() {
  const app = useApp();
  const [catalog, setCatalog] = useState<{ providers: any[]; models: any[] }>({ providers: [], models: [] });
  const [assignments, setAssignments] = useState<Record<string, { provider_id: string; model: string }>>({});
  const [modal, setModal] = useState<null | { mode: "add" } | { mode: "edit"; provider: any }>(null);
  const [fetchingModels, setFetchingModels] = useState<string | null>(null);
  const [discovered, setDiscovered] = useState<Record<string, string[]>>({});
  const [testing, setTesting] = useState<string | null>(null);

  const loadAssignments = useCallback(async () => {
    try {
      setAssignments(await api("/api/models/assignments"));
    } catch {}
  }, []);

  useEffect(() => {
    api<any>("/api/providers/catalog/all").then(setCatalog).catch(() => {});
    loadAssignments();
  }, [loadAssignments]);

  const remove = async (p: any) => {
    if (!confirm(`Delete provider "${p.name}"? Its API key will be removed from the vault.`)) return;
    try {
      await api(`/api/providers/${p.id}`, { method: "DELETE" });
      app.toast("Provider deleted", "ok");
      await app.refreshProviders();
    } catch (e: any) {
      app.toast(e.message, "error");
    }
  };

  const toggle = async (p: any) => {
    try {
      await api(`/api/providers/${p.id}`, { method: "PATCH", json: { enabled: !p.enabled } });
      await app.refreshProviders();
    } catch (e: any) {
      app.toast(e.message, "error");
    }
  };

  const test = async (p: any) => {
    setTesting(p.id);
    try {
      const res = await api(`/api/providers/${p.id}/test`, { method: "POST" });
      app.toast(res.ok ? `${p.name}: connected (${res.models?.length ?? 0} models)` : `${p.name}: ${res.error || "failed"}`, res.ok ? "ok" : "error");
      await app.refreshProviders();
    } catch (e: any) {
      app.toast(e.message, "error");
    } finally {
      setTesting(null);
    }
  };

  const discover = async (p: any) => {
    setFetchingModels(p.id);
    try {
      const res = await api<{ models: string[] }>(`/api/providers/${p.id}/models`);
      setDiscovered((d) => ({ ...d, [p.id]: res.models }));
      app.toast(`Found ${res.models.length} models`, "ok");
    } catch (e: any) {
      app.toast(e.message, "error");
    } finally {
      setFetchingModels(null);
    }
  };

  const assign = async (task: string, provider_id: string, model: string) => {
    try {
      await api("/api/models/assignments", { method: "POST", json: { task, provider_id, model } });
      setAssignments((a) => ({ ...a, [task]: { provider_id, model } }));
      app.toast("Assignment saved", "ok");
    } catch (e: any) {
      app.toast(e.message, "error");
    }
  };

  const providers = app.providers;

  return (
    <>
      <div className="topbar">
        <div>
          <div className="topbar-title">AI Models</div>
          <div className="topbar-sub">Providers, API keys (encrypted vault), model discovery and per-task assignments</div>
        </div>
        <div className="row gap-8">
          <button className="btn" onClick={() => app.refreshProviders()}><RefreshCw size={13} /> Refresh</button>
          <button className="btn btn-primary" onClick={() => setModal({ mode: "add" })}><Plus size={13} /> Add provider</button>
        </div>
      </div>

      <div className="workspace">
        <div className="workspace-pad">
          <h1 className="page-title">Configured providers</h1>
          <p className="page-desc">
            API keys are stored in the encrypted vault and never returned by the API — only a <span className="mono">has_key</span> flag is exposed.
            Use a local provider (Ollama) with <b>Local-only mode</b> to keep file contents on this machine.
          </p>

          {providers.length === 0 ? (
            <div className="empty-state">
              <div className="empty-icon"><Cpu size={20} /></div>
              <div className="strong" style={{ color: "var(--text)" }}>No AI providers configured</div>
              <div className="small mt-8">Add a provider to start chatting with the agent. You can use a local Ollama server with no API key.</div>
              <button className="btn btn-primary mt-16" onClick={() => setModal({ mode: "add" })}><Plus size={13} /> Add provider</button>
            </div>
          ) : (
            <div className="grid grid-2" style={{ marginBottom: 26 }}>
              {providers.map((p: any) => (
                <div key={p.id} className="card">
                  <div className="row-between" style={{ marginBottom: 10 }}>
                    <div className="row gap-8">
                      <div className="empty-icon" style={{ width: 36, height: 36, borderRadius: 14, margin: 0 }}>
                        {p.is_local ? <HardDrive size={17} /> : <Cloud size={17} />}
                      </div>
                      <div>
                        <div className="strong" style={{ fontSize: 14 }}>{p.name}</div>
                        <div className="tiny faint mono">{p.kind} · {p.api_format}</div>
                      </div>
                    </div>
                    <div className="row gap-4">
                      {p.is_local ? <span className="badge badge-ok tiny"><HardDrive size={9} /> local</span> : <span className="badge tiny"><Cloud size={9} /> cloud</span>}
                      {p.enabled ? <span className="badge badge-ok tiny">enabled</span> : <span className="badge tiny">disabled</span>}
                    </div>
                  </div>

                  <div className="small muted mono truncate" style={{ marginBottom: 8 }} title={p.base_url}>{p.base_url}</div>

                  <div className="row wrap gap-4" style={{ marginBottom: 10 }}>
                    <span className={`badge tiny ${p.has_key ? "badge-ok" : ""}`}>
                      <KeyRound size={9} /> {p.has_key ? "API key stored" : "no API key"}
                    </span>
                    <span className="badge tiny mono truncate" style={{ maxWidth: 200 }}>{p.default_model || "no default model"}</span>
                    <span className={`badge tiny ${p.last_status === "ok" ? "badge-ok" : p.last_status === "error" ? "badge-danger" : ""}`}>
                      {p.last_status === "ok" ? <CheckCircle2 size={9} /> : p.last_status === "error" ? <XCircle size={9} /> : <CircleDot size={9} />}
                      {p.last_status}
                    </span>
                  </div>
                  {p.last_error && <div className="tiny" style={{ color: "var(--danger)", marginBottom: 8, wordBreak: "break-word" }}>{p.last_error}</div>}

                  <div className="row wrap gap-4">
                    <button className="btn btn-sm" onClick={() => test(p)} disabled={testing === p.id}>
                      {testing === p.id ? <span className="spinner" /> : <Zap size={11} />} Test
                    </button>
                    <button className="btn btn-sm" onClick={() => discover(p)} disabled={fetchingModels === p.id}>
                      {fetchingModels === p.id ? <span className="spinner" /> : <RefreshCw size={11} />} Models
                    </button>
                    <button className="btn btn-sm" onClick={() => setModal({ mode: "edit", provider: p })}><Settings2 size={11} /> Edit</button>
                    <button className="btn btn-sm" onClick={() => toggle(p)}>{p.enabled ? "Disable" : "Enable"}</button>
                    <button type="button" className="icon-btn icon-btn-sm" style={{ color: "var(--error)", marginLeft: "auto" }} aria-label={`Delete provider ${p.name}`} title="Delete provider" onClick={() => remove(p)}><Trash2 size={14} /></button>
                  </div>

                  {discovered[p.id] && (
                    <div className="mt-8">
                      <div className="tiny faint" style={{ marginBottom: 4 }}>AVAILABLE MODELS ({discovered[p.id].length})</div>
                      <div className="row wrap gap-4" style={{ maxHeight: 110, overflowY: "auto" }}>
                        {discovered[p.id].slice(0, 60).map((m) => (
                          <button
                            key={m}
                            className={`badge tiny mono ${p.default_model === m ? "badge-ok" : ""}`}
                            style={{ cursor: "pointer" }}
                            title="Set as default model"
                            onClick={async () => {
                              try {
                                await api(`/api/providers/${p.id}`, { method: "PATCH", json: { default_model: m } });
                                app.toast(`Default model → ${m}`, "ok");
                                app.refreshProviders();
                              } catch (e: any) {
                                app.toast(e.message, "error");
                              }
                            }}
                          >
                            {m}
                          </button>
                        ))}
                      </div>
                    </div>
                  )}
                </div>
              ))}
            </div>
          )}

          {/* Task assignments */}
          <div className="row gap-8" style={{ marginBottom: 8 }}>
            <Settings2 size={16} style={{ color: "var(--accent)" }} />
            <div className="strong" style={{ fontSize: 15 }}>Model assignments</div>
          </div>
          <p className="page-desc">Optionally pin a provider + model to a specific task. Unassigned tasks use the chat selector / provider default.</p>
          <div className="card" style={{ padding: 0, overflow: "hidden", marginBottom: 28 }}>
            <table className="table">
              <thead><tr><th>Task</th><th>Provider</th><th>Model</th><th style={{ width: 90 }}></th></tr></thead>
              <tbody>
                {TASKS.map((t) => {
                  const cur = assignments[t.key];
                  return <AssignmentRow key={t.key} task={t} current={cur} providers={providers} discovered={discovered} onSave={(pid, model) => assign(t.key, pid, model)} />;
                })}
              </tbody>
            </table>
          </div>

          {/* Catalog */}
          <div className="strong" style={{ fontSize: 15, marginBottom: 8 }}>Provider catalog</div>
          <p className="page-desc">Reference list of supported providers and example models. Click a provider to prefill the add form.</p>
          <div className="grid grid-3">
            {(catalog.providers ?? []).map((c) => (
              <button
                key={c.kind}
                className="card card-interactive"
                style={{ textAlign: "left", cursor: "pointer" }}
                onClick={() => setModal({ mode: "add", preset: c } as any)}
              >
                <div className="row-between" style={{ marginBottom: 4 }}>
                  <span className="strong small">{c.name}</span>
                  {c.is_local && <span className="badge tiny badge-ok">local</span>}
                </div>
                <div className="tiny faint mono truncate" title={c.base_url}>{c.base_url || "enter base URL"}</div>
                <div className="row wrap gap-4 mt-8">
                  {(catalog.models ?? []).filter((m) => m.kind === c.kind).slice(0, 2).map((m) => (
                    <span key={m.id} className="badge tiny mono">{m.id}</span>
                  ))}
                </div>
              </button>
            ))}
          </div>
        </div>
      </div>

      {modal && <ProviderModal mode={modal} catalog={catalog} onClose={() => setModal(null)} onSaved={() => { setModal(null); app.refreshProviders(); }} />}
    </>
  );
}

function AssignmentRow({ task, current, providers, discovered, onSave }: { task: any; current: any; providers: any[]; discovered: Record<string, string[]>; onSave: (pid: string, model: string) => void }) {
  const [pid, setPid] = useState(current?.provider_id ?? "");
  const [model, setModel] = useState(current?.model ?? "");
  useEffect(() => { setPid(current?.provider_id ?? ""); setModel(current?.model ?? ""); }, [current?.provider_id, current?.model]);
  const p = providers.find((x) => x.id === pid);
  const suggestions = Array.from(new Set([...(discovered[pid] ?? []), ...(([] as string[]))]));
  return (
    <tr>
      <td className="small strong">{task.label}</td>
      <td>
        <select className="select" style={{ padding: "4px 7px", fontSize: 12 }} value={pid} onChange={(e) => { setPid(e.target.value); setModel(""); }}>
          <option value="">— use default —</option>
          {providers.map((x) => <option key={x.id} value={x.id}>{x.name}</option>)}
        </select>
      </td>
      <td>
        <input className="input mono" style={{ padding: "4px 7px", fontSize: 12 }} list={`models-${task.key}`} value={model} onChange={(e) => setModel(e.target.value)} placeholder={p?.default_model || "model id"} />
        <datalist id={`models-${task.key}`}>{suggestions.map((m) => <option key={m} value={m} />)}</datalist>
      </td>
      <td>
        <button className="btn btn-sm btn-primary" disabled={!pid || !model} onClick={() => onSave(pid, model)}><Save size={11} /> Save</button>
      </td>
    </tr>
  );
}

function ProviderModal({ mode, catalog, onClose, onSaved }: { mode: any; catalog: any; onClose: () => void; onSaved: () => void }) {
  const app = useApp();
  const preset = mode.mode === "add" ? mode.preset : null;
  const existing = mode.mode === "edit" ? mode.provider : null;
  const [form, setForm] = useState<any>(() => {
    if (existing) return { ...existing, api_key: "" };
    if (preset) return { ...EMPTY, name: preset.name, kind: preset.kind, base_url: preset.base_url, auth_method: preset.auth_method, api_format: preset.api_format, is_local: !!preset.is_local };
    return { ...EMPTY };
  });
  const [showKey, setShowKey] = useState(false);
  const [busy, setBusy] = useState(false);
  const [savedId, setSavedId] = useState<string>(existing?.id ?? "");
  const [fetchedModels, setFetchedModels] = useState<string[]>([]);
  const [fetching, setFetching] = useState(false);
  const set = (k: string, v: any) => setForm((f: any) => ({ ...f, [k]: v }));

  const applyKind = (kind: string) => {
    const c = (catalog.providers ?? []).find((x: any) => x.kind === kind);
    if (!c) return;
    setForm((f: any) => ({
      ...f, kind, name: f.name || c.name, base_url: c.base_url, auth_method: c.auth_method,
      api_format: c.api_format, is_local: !!c.is_local, default_model: f.default_model || "",
    }));
  };

  const derivedName = () => {
    if (form.name.trim()) return form.name.trim();
    try { return new URL(form.base_url).hostname.replace(/^www\./, ""); } catch { return form.kind || "provider"; }
  };

  const fetchModels = async () => {
    if (!form.base_url.trim()) return app.toast("Base URL is required", "error");
    setFetching(true);
    try {
      const res = await api<any>("/api/quick/model", {
        method: "POST",
        json: {
          base_url: form.base_url.trim(), key: form.api_key || "", name: derivedName(),
          model: form.default_model || "", kind: form.kind || "", api_format: form.api_format || "",
        },
      });
      setSavedId(res.provider?.id ?? savedId);
      setFetchedModels(res.models ?? []);
      if (res.provider) {
        setForm((f: any) => ({
          ...f,
          name: res.provider.name ?? f.name,
          kind: res.provider.kind ?? f.kind,
          base_url: res.provider.base_url ?? f.base_url,
          auth_method: res.provider.auth_method ?? f.auth_method,
          api_format: res.provider.api_format ?? f.api_format,
          is_local: !!res.provider.is_local,
          default_model: res.model || res.provider.default_model || f.default_model,
        }));
      }
      if (res.ok) app.toast(`Connected — ${res.models?.length ?? 0} model(s) found${res.model ? ` · default ${res.model}` : ""}`, "ok");
      else app.toast(`Saved, but model fetch failed: ${res.error || "check URL/key"}`, "error");
      app.refreshProviders();
    } catch (e: any) {
      app.toast(e.message, "error");
    } finally {
      setFetching(false);
    }
  };

  const save = async () => {
    if (!form.base_url.trim()) return app.toast("Base URL is required", "error");
    setBusy(true);
    try {
      const payload: any = {
        name: derivedName(), kind: form.kind, base_url: form.base_url.trim(),
        auth_method: form.auth_method, api_format: form.api_format,
        default_model: form.default_model ?? "", is_local: !!form.is_local, enabled: form.enabled ?? true,
      };
      if (form.api_key) payload.api_key = form.api_key;
      if (savedId) {
        if (form.api_key === "") delete payload.api_key;
        await api(`/api/providers/${savedId}`, { method: "PATCH", json: payload });
        app.toast("Provider updated", "ok");
      } else {
        const created = await api<any>("/api/providers", { method: "POST", json: payload });
        app.toast("Provider added", "ok");
        try {
          const res = await api<{ models: string[] }>(`/api/providers/${created.id}/models`);
          if (res.models?.length) {
            setFetchedModels(res.models);
            setSavedId(created.id);
            app.toast(`Found ${res.models.length} model(s)`, "ok");
            app.refreshProviders();
            if (!form.default_model) {
              const chosen = res.models.find((m) => m === "gpt-4o-mini") ?? res.models[0];
              await api(`/api/providers/${created.id}`, { method: "PATCH", json: { default_model: chosen } });
              app.toast(`Default model → ${chosen}`, "ok");
              app.refreshProviders();
            }
            return;
          }
        } catch { /* keep the provider even if model listing fails */ }
      }
      onSaved();
    } catch (e: any) {
      app.toast(e.message, "error");
    } finally {
      setBusy(false);
    }
  };

  const needsKey = form.auth_method !== "none";

  return (
    <div className="modal-backdrop" onClick={onClose}>
      <div className="modal" style={{ maxWidth: 600 }} onClick={(e) => e.stopPropagation()}>
        <div className="modal-title">
          <span className="row gap-8"><Cpu size={18} /> {existing ? "Edit provider" : "Add AI provider"}</span>
          <button type="button" className="icon-btn icon-btn-sm" aria-label="Close provider dialog" onClick={onClose}><X size={16} /></button>
        </div>

        <div className="grid grid-2">
          <div className="field">
            <label className="field-label">Provider type</label>
            <select className="select" value={form.kind} onChange={(e) => applyKind(e.target.value)}>
              {(catalog.providers ?? []).map((c: any) => <option key={c.kind} value={c.kind}>{c.name}</option>)}
            </select>
          </div>
          <div className="field">
            <label className="field-label">Display name</label>
            <input className="input" value={form.name} onChange={(e) => set("name", e.target.value)} placeholder="My OpenAI" />
          </div>
        </div>

        <div className="field">
          <label className="field-label">Base URL</label>
          <input className="input mono" value={form.base_url} onChange={(e) => set("base_url", e.target.value)} placeholder="https://api.example.com/v1" />
          <div className="tiny faint" style={{ marginTop: 3 }}>The provider type, auth method and wire format are detected from this URL. You can also paste any OpenAI-compatible endpoint.</div>
        </div>

        <div className="grid grid-2">
          <div className="field">
            <label className="field-label">API format</label>
            <select className="select" value={form.api_format} onChange={(e) => set("api_format", e.target.value)}>
              <option value="openai">OpenAI-compatible</option>
              <option value="anthropic">Anthropic</option>
              <option value="gemini">Gemini</option>
            </select>
          </div>
          <div className="field">
            <label className="field-label">Auth method</label>
            <select className="select" value={form.auth_method} onChange={(e) => set("auth_method", e.target.value)}>
              <option value="bearer">Bearer token</option>
              <option value="x-api-key">x-api-key header</option>
              <option value="query-key">Query parameter key</option>
              <option value="none">None (local)</option>
            </select>
          </div>
        </div>

        <div className="grid grid-2">
          <div className="field">
            <label className="field-label">Default model</label>
            <input className="input mono" value={form.default_model ?? ""} onChange={(e) => set("default_model", e.target.value)} placeholder="gpt-4o-mini" />
          </div>
          <div className="field">
            <label className="field-label">Fallback model</label>
            <input className="input mono" value={form.fallback_model ?? ""} onChange={(e) => set("fallback_model", e.target.value)} placeholder="optional" />
          </div>
        </div>

        {needsKey && (
          <div className="field">
            <label className="field-label">API key {existing?.has_key && <span className="faint">(leave blank to keep current)</span>}</label>
            <div className="row gap-4">
              <input
                className="input mono grow"
                type={showKey ? "text" : "password"}
                value={form.api_key ?? ""}
                onChange={(e) => set("api_key", e.target.value)}
                placeholder={existing?.has_key ? "••••••••••••" : "sk-…"}
                autoComplete="off"
              />
              <button type="button" className="icon-btn icon-btn-sm" aria-label={showKey ? "Hide API key" : "Show API key"} title={showKey ? "Hide" : "Show"} onClick={() => setShowKey((v) => !v)}>{showKey ? <EyeOff size={14} /> : <Eye size={14} />}</button>
              {existing?.has_key && (
                <button className="btn btn-sm btn-danger" title="Remove stored key" onClick={async () => {
                  try {
                    await api(`/api/providers/${existing.id}`, { method: "PATCH", json: { api_key: "" } });
                    app.toast("API key removed", "ok");
                    onSaved();
                  } catch (e: any) {
                    app.toast(e.message, "error");
                  }
                }}>Remove key</button>
              )}
            </div>
            <div className="tiny faint" style={{ marginTop: 3 }}>Stored encrypted in the local vault. Never persisted in SQLite, never returned by the API, never logged.</div>
          </div>
        )}

        <div className="row gap-12" style={{ marginBottom: 14 }}>
          <label className="row gap-4 small muted" style={{ cursor: "pointer" }}>
            <input type="checkbox" checked={!!form.is_local} onChange={(e) => set("is_local", e.target.checked)} /> Runs locally
          </label>
          <label className="row gap-4 small muted" style={{ cursor: "pointer" }}>
            <input type="checkbox" checked={form.enabled ?? true} onChange={(e) => set("enabled", e.target.checked)} /> Enabled
          </label>
        </div>

        {fetchedModels.length > 0 && (
          <div className="field">
            <label className="field-label">Models found ({fetchedModels.length}) — click one to set as default</label>
            <div className="row wrap gap-4" style={{ maxHeight: 120, overflowY: "auto" }}>
              {fetchedModels.slice(0, 80).map((m) => (
                <button
                  key={m}
                  type="button"
                  className={`badge tiny mono ${form.default_model === m ? "badge-ok" : ""}`}
                  style={{ cursor: "pointer" }}
                  onClick={() => {
                    set("default_model", m);
                    if (savedId) {
                      api(`/api/providers/${savedId}`, { method: "PATCH", json: { default_model: m } })
                        .then(() => { app.toast(`Default model → ${m}`, "ok"); app.refreshProviders(); })
                        .catch((e: any) => app.toast(e.message, "error"));
                    }
                  }}
                >
                  {m}
                </button>
              ))}
            </div>
          </div>
        )}

        <div className="row gap-8">
          <button className="btn btn-primary" onClick={save} disabled={busy}>
            {busy ? <span className="spinner" /> : <Plus size={13} />} {savedId ? "Save changes" : "Add provider"}
          </button>
          <button className="btn" onClick={fetchModels} disabled={fetching}>
            {fetching ? <span className="spinner" /> : <RefreshCw size={13} />} Fetch models
          </button>
          <button className="btn" onClick={onClose}>{savedId ? "Close" : "Cancel"}</button>
        </div>
      </div>
    </div>
  );
}
