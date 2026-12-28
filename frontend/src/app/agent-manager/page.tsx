"use client";

import React, { useCallback, useEffect, useState } from "react";
import { Bot, Plus, Power, PowerOff, Save, Trash2, RefreshCw } from "lucide-react";
import { api } from "@/lib/api";
import { useApp } from "@/lib/store";

export default function AgentManagerPage() {
  const app = useApp();
  const [agents, setAgents] = useState<any[]>([]);
  const [meta, setMeta] = useState<{ permissions: string[]; tools: string[] }>({ permissions: [], tools: [] });
  const [selected, setSelected] = useState<any>(null);
  const [creating, setCreating] = useState(false);

  const load = useCallback(async () => {
    try {
      const [list, m] = await Promise.all([api<any[]>("/api/agent-manager"), api<any>("/api/agent-manager/permissions")]);
      setAgents(list);
      setMeta(m);
      setSelected((cur: any) => list.find((a: any) => a.id === cur?.id) ?? list[0] ?? null);
    } catch (e: any) {
      app.toast(e.message, "error");
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  useEffect(() => { load(); }, [load]);

  const setActive = (agent: any) => {
    app.setAgent(agent.id);
    app.toast(`Active agent: ${agent.name}`, "ok");
  };

  const toggle = async (agent: any) => {
    try {
      await api(`/api/agent-manager/${agent.id}`, { method: "PATCH", json: { enabled: !agent.enabled } });
      load();
    } catch (e: any) {
      app.toast(e.message, "error");
    }
  };

  const save = async () => {
    if (!selected) return;
    try {
      await api(`/api/agent-manager/${selected.id}`, {
        method: "PATCH",
        json: {
          name: selected.name, description: selected.description,
          instructions: selected.instructions, tools: selected.tools,
          permissions: selected.permissions, model: selected.model || "",
        },
      });
      app.toast("Agent saved", "ok");
      load();
    } catch (e: any) {
      app.toast(e.message, "error");
    }
  };

  const remove = async (agent: any) => {
    if (!confirm(`Delete agent "${agent.name}"?`)) return;
    try {
      await api(`/api/agent-manager/${agent.id}`, { method: "DELETE" });
      load();
    } catch (e: any) {
      app.toast(e.message, "error");
    }
  };

  const create = async () => {
    try {
      const created = await api<any>("/api/agent-manager", {
        method: "POST",
        json: { name: `Agent ${agents.length + 1}`, description: "Custom agent", instructions: "You are a specialized LOOP agent.", tools: [], permissions: [] },
      });
      setCreating(false);
      await load();
      setSelected(created);
    } catch (e: any) {
      app.toast(e.message, "error");
    }
  };

  const toggleIn = (key: "tools" | "permissions", value: string) => {
    if (!selected) return;
    const list: string[] = selected[key] ?? [];
    setSelected({ ...selected, [key]: list.includes(value) ? list.filter((v) => v !== value) : [...list, value] });
  };

  return (
    <>
      <div className="topbar">
        <div>
          <div className="topbar-title">Agent Manager</div>
          <div className="topbar-sub">Enable, configure and switch specialized agents · each has its own instructions, tools, permissions and model</div>
        </div>
        <div className="row gap-8">
          <button className="btn" onClick={load}><RefreshCw size={13} /> Refresh</button>
          <button className="btn btn-primary" onClick={create} disabled={creating}><Plus size={13} /> New agent</button>
        </div>
      </div>

      <div className="workspace">
        <div className="workspace-pad">
          <div className="grid grid-2" style={{ alignItems: "start" }}>
            <div style={{ display: "flex", flexDirection: "column", gap: 8 }}>
              {agents.map((a) => (
                <div
                  key={a.id}
                  className="card card-interactive"
                  style={{ padding: 13, cursor: "pointer", borderColor: selected?.id === a.id ? "color-mix(in srgb, var(--accent) 50%, var(--border))" : undefined }}
                  onClick={() => setSelected(a)}
                >
                  <div className="row-between gap-8">
                    <div className="row gap-8" style={{ minWidth: 0 }}>
                      <Bot size={15} />
                      <div style={{ minWidth: 0 }}>
                        <div className="small strong truncate">{a.name}</div>
                        <div className="tiny faint mono">{a.id}{a.builtin ? " · builtin" : ""}</div>
                      </div>
                    </div>
                    <div className="row gap-4">
                      {app.agent === a.id && <span className="badge badge-ok tiny">active</span>}
                      <button
                        className="icon-btn icon-btn-sm"
                        title={a.enabled ? "Disable" : "Enable"}
                        onClick={(e) => { e.stopPropagation(); toggle(a); }}
                      >
                        {a.enabled ? <Power size={13} /> : <PowerOff size={13} />}
                      </button>
                    </div>
                  </div>
                  <div className="tiny muted mt-8">{a.description}</div>
                </div>
              ))}
            </div>

            {selected ? (
              <div className="card">
                <div className="row-between" style={{ marginBottom: 10 }}>
                  <span className="strong small">{selected.name}</span>
                  <div className="row gap-4">
                    <button className="btn btn-sm" onClick={() => setActive(selected)}>Use in chat</button>
                    {!selected.builtin && (
                      <button className="icon-btn icon-btn-sm" style={{ color: "var(--danger)" }} onClick={() => remove(selected)} aria-label="Delete agent"><Trash2 size={13} /></button>
                    )}
                  </div>
                </div>
                <div className="field">
                  <label className="field-label">Name</label>
                  <input className="input" value={selected.name} onChange={(e) => setSelected({ ...selected, name: e.target.value })} />
                </div>
                <div className="field">
                  <label className="field-label">Description</label>
                  <input className="input" value={selected.description} onChange={(e) => setSelected({ ...selected, description: e.target.value })} />
                </div>
                <div className="field">
                  <label className="field-label">Instructions</label>
                  <textarea className="textarea" rows={4} value={selected.instructions} onChange={(e) => setSelected({ ...selected, instructions: e.target.value })} />
                </div>
                <div className="field">
                  <label className="field-label">Model override (optional)</label>
                  <input className="input mono" value={selected.model ?? ""} onChange={(e) => setSelected({ ...selected, model: e.target.value })} placeholder="use the active model" />
                </div>

                <div className="field">
                  <label className="field-label">Tools — empty means all allowed tools</label>
                  <div className="row wrap gap-4">
                    {meta.tools.map((t) => (
                      <button
                        key={t}
                        className={`badge tiny${(selected.tools ?? []).includes(t) ? " badge-ok" : ""}`}
                        style={{ cursor: "pointer" }}
                        onClick={() => toggleIn("tools", t)}
                      >{t}</button>
                    ))}
                  </div>
                </div>

                <div className="field">
                  <label className="field-label">Permissions</label>
                  <div className="row wrap gap-4">
                    {meta.permissions.map((p) => (
                      <button
                        key={p}
                        className={`badge tiny${(selected.permissions ?? []).includes(p) ? " badge-ok" : ""}`}
                        style={{ cursor: "pointer" }}
                        onClick={() => toggleIn("permissions", p)}
                      >{p}</button>
                    ))}
                  </div>
                </div>

                <button className="btn btn-primary mt-12" onClick={save}><Save size={13} /> Save agent</button>
              </div>
            ) : (
              <div className="empty-state"><div className="empty-icon"><Bot size={20} /></div><div className="muted">Select an agent.</div></div>
            )}
          </div>
        </div>
      </div>
    </>
  );
}
