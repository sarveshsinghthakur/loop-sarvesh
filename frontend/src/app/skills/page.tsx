"use client";

import React, { useCallback, useEffect, useState } from "react";
import { Layers, Plus, RefreshCw, Trash2, Download, Upload, X, CheckCircle2, Circle } from "lucide-react";
import { api } from "@/lib/api";
import { useApp } from "@/lib/store";

export default function SkillsPage() {
  const app = useApp();
  const [skills, setSkills] = useState<any[]>([]);
  const [agents, setAgents] = useState<any[]>([]);
  const [loading, setLoading] = useState(true);
  const [creating, setCreating] = useState(false);
  const [importing, setImporting] = useState(false);
  const [selected, setSelected] = useState<string | null>(null);

  const load = useCallback(async () => {
    setLoading(true);
    try {
      const [res, agentList] = await Promise.all([
        api<any>("/api/skills"),
        api<any[]>("/api/agent-manager").catch(() => []),
      ]);
      setSkills(res?.skills ?? []);
      setAgents(agentList ?? []);
    } catch (e: any) {
      app.toast(e.message, "error");
    } finally {
      setLoading(false);
    }
  }, [app]);

  useEffect(() => {
    load();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  const toggle = async (skill: any) => {
    try {
      await api(`/api/skills/${skill.id}`, { method: "PATCH", json: { enabled: !skill.enabled } });
      load();
    } catch (e: any) {
      app.toast(e.message, "error");
    }
  };

  const remove = async (skill: any) => {
    if (!confirm(`Delete skill "${skill.name}"?`)) return;
    try {
      await api(`/api/skills/${skill.id}`, { method: "DELETE" });
      app.toast("Skill deleted", "ok");
      load();
    } catch (e: any) {
      app.toast(e.message, "error");
    }
  };

  const exportSkill = async (skill: any) => {
    try {
      const data = await api<any>(`/api/skills/${skill.id}/export`);
      const blob = new Blob([JSON.stringify(data, null, 2)], { type: "application/json" });
      const url = URL.createObjectURL(blob);
      const a = document.createElement("a");
      a.href = url;
      a.download = `skill-${skill.id}.json`;
      a.click();
      URL.revokeObjectURL(url);
    } catch (e: any) {
      app.toast(e.message, "error");
    }
  };

  const current = skills.find((s) => s.id === selected) ?? null;

  return (
    <>
      <div className="topbar">
        <div>
          <div className="topbar-title">Skills</div>
          <div className="topbar-sub">Reusable instruction packs. Enabled skills are added to the system prompt of the agents they list.</div>
        </div>
        <div className="row gap-8">
          <button className="btn" onClick={load}><RefreshCw size={13} /> Refresh</button>
          <button className="btn" onClick={() => setImporting(true)}><Upload size={13} /> Import</button>
          <button className="btn btn-primary" onClick={() => setCreating(true)}><Plus size={13} /> New skill</button>
        </div>
      </div>

      <div className="workspace">
        <div className="workspace-pad">
          {loading ? (
            <div className="row gap-8 muted small"><span className="spinner" /> Loading…</div>
          ) : skills.length === 0 ? (
            <div className="empty-state">
              <div className="empty-icon"><Layers size={20} /></div>
              <div className="strong" style={{ color: "var(--text)" }}>No skills yet</div>
              <div className="small mt-8">Create a skill to give your agents a checklist or house style.</div>
            </div>
          ) : (
            <div className="grid grid-2">
              {skills.map((s) => (
                <div key={s.id} className="card">
                  <div className="row-between" style={{ marginBottom: 8 }}>
                    <button
                      type="button"
                      className="row gap-8"
                      style={{ background: "none", border: 0, color: "inherit", cursor: "pointer", textAlign: "left" }}
                      onClick={() => setSelected(s.id)}
                    >
                      <div className="empty-icon" style={{ width: 34, height: 34, borderRadius: 12, margin: 0 }}>
                        {s.enabled ? <CheckCircle2 size={16} /> : <Circle size={16} />}
                      </div>
                      <div>
                        <div className="strong" style={{ fontSize: 14 }}>{s.name}</div>
                        <div className="tiny faint mono">{s.id} · {s.category}</div>
                      </div>
                    </button>
                    <span className={`badge ${s.enabled ? "badge-ok" : ""}`}>{s.enabled ? "on" : "off"}</span>
                  </div>

                  {s.description && <div className="muted small" style={{ lineHeight: 1.55, marginBottom: 8 }}>{s.description}</div>}
                  <div className="row wrap gap-4" style={{ marginBottom: 10 }}>
                    {s.builtin && <span className="badge tiny">built-in</span>}
                    {(s.agents ?? []).length === 0
                      ? <span className="badge tiny">all agents</span>
                      : (s.agents ?? []).map((a: string) => <span key={a} className="badge tiny mono">{a}</span>)}
                  </div>

                  <div className="row wrap gap-4">
                    <button className="btn btn-sm" onClick={() => toggle(s)}>{s.enabled ? "Disable" : "Enable"}</button>
                    <button className="btn btn-sm" onClick={() => exportSkill(s)}><Download size={11} /> Export</button>
                    {!s.builtin && (
                      <button type="button" className="icon-btn icon-btn-sm" style={{ color: "var(--error)", marginLeft: "auto" }} aria-label={`Delete skill ${s.name}`} onClick={() => remove(s)}>
                        <Trash2 size={14} />
                      </button>
                    )}
                  </div>
                </div>
              ))}
            </div>
          )}
        </div>
      </div>

      {current && (
        <div className="modal-backdrop" onClick={() => setSelected(null)}>
          <div className="modal" style={{ maxWidth: 620 }} onClick={(e) => e.stopPropagation()}>
            <div className="modal-title">
              <span className="row gap-8"><Layers size={18} /> {current.name}</span>
              <button type="button" className="icon-btn icon-btn-sm" aria-label="Close skill" onClick={() => setSelected(null)}><X size={16} /></button>
            </div>
            <pre className="code" style={{ whiteSpace: "pre-wrap", maxHeight: 340, overflow: "auto" }}>{current.instructions}</pre>
            <div className="tiny faint mt-8">Applies to: {(current.agents ?? []).join(", ") || "all agents"}</div>
          </div>
        </div>
      )}

      {creating && (
        <SkillForm agents={agents} onClose={() => setCreating(false)} onSaved={() => { setCreating(false); load(); }} />
      )}

      {importing && (
        <ImportSkill onClose={() => setImporting(false)} onSaved={() => { setImporting(false); load(); }} />
      )}
    </>
  );
}

function SkillForm({ agents, onClose, onSaved }: { agents: any[]; onClose: () => void; onSaved: () => void }) {
  const app = useApp();
  const [name, setName] = useState("");
  const [description, setDescription] = useState("");
  const [instructions, setInstructions] = useState("");
  const [picked, setPicked] = useState<string[]>([]);
  const [busy, setBusy] = useState(false);

  const save = async () => {
    if (!name.trim() || !instructions.trim()) {
      app.toast("Name and instructions are required", "error");
      return;
    }
    setBusy(true);
    try {
      await api("/api/skills", {
        method: "POST",
        json: { name: name.trim(), description: description.trim(), instructions: instructions.trim(), agents: picked },
      });
      app.toast("Skill created", "ok");
      onSaved();
    } catch (e: any) {
      app.toast(e.message, "error");
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="modal-backdrop" onClick={onClose}>
      <div className="modal" style={{ maxWidth: 620 }} onClick={(e) => e.stopPropagation()}>
        <div className="modal-title">
          <span className="row gap-8"><Plus size={18} /> New skill</span>
          <button type="button" className="icon-btn icon-btn-sm" aria-label="Close new skill dialog" onClick={onClose}><X size={16} /></button>
        </div>
        <div className="field">
          <label className="field-label" htmlFor="skill-name">Name</label>
          <input id="skill-name" className="input" value={name} onChange={(e) => setName(e.target.value)} placeholder="e.g. Release checklist" />
        </div>
        <div className="field">
          <label className="field-label" htmlFor="skill-description">Description (optional)</label>
          <input id="skill-description" className="input" value={description} onChange={(e) => setDescription(e.target.value)} placeholder="What this skill is for" />
        </div>
        <div className="field">
          <label className="field-label" htmlFor="skill-instructions">Instructions</label>
          <textarea
            id="skill-instructions"
            className="input mono"
            rows={8}
            value={instructions}
            onChange={(e) => setInstructions(e.target.value)}
            placeholder="Steps the agent must follow…"
            style={{ height: "auto", minHeight: 150, paddingTop: 8 }}
          />
          <div className="tiny faint" style={{ marginTop: 3 }}>Added to the system prompt of the agents you pick. It cannot grant permissions.</div>
        </div>
        <div className="field">
          <label className="field-label">Agents</label>
          <div className="row wrap gap-4">
            {(agents.length ? agents : [{ id: "assistant", name: "Assistant" }]).map((a) => {
              const on = picked.includes(a.id);
              return (
                <button
                  key={a.id}
                  type="button"
                  className={`badge tiny${on ? " badge-ok" : ""}`}
                  style={{ cursor: "pointer" }}
                  onClick={() => setPicked((p) => (on ? p.filter((x) => x !== a.id) : [...p, a.id]))}
                >
                  {a.name}
                </button>
              );
            })}
          </div>
          <div className="tiny faint" style={{ marginTop: 4 }}>No agent picked means every agent gets the skill.</div>
        </div>
        <div className="row gap-8">
          <button className="btn btn-primary" onClick={save} disabled={busy}>
            {busy ? <span className="spinner" /> : <Plus size={13} />} Create skill
          </button>
          <button className="btn" onClick={onClose}>Cancel</button>
        </div>
      </div>
    </div>
  );
}

function ImportSkill({ onClose, onSaved }: { onClose: () => void; onSaved: () => void }) {
  const app = useApp();
  const [text, setText] = useState("");
  const [busy, setBusy] = useState(false);

  const run = async () => {
    let payload: any;
    try {
      payload = JSON.parse(text);
    } catch {
      app.toast("That is not valid JSON", "error");
      return;
    }
    setBusy(true);
    try {
      await api("/api/skills/import", { method: "POST", json: { skill: payload, overwrite: true } });
      app.toast("Skill imported", "ok");
      onSaved();
    } catch (e: any) {
      app.toast(e.message, "error");
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="modal-backdrop" onClick={onClose}>
      <div className="modal" style={{ maxWidth: 620 }} onClick={(e) => e.stopPropagation()}>
        <div className="modal-title">
          <span className="row gap-8"><Upload size={18} /> Import skill</span>
          <button type="button" className="icon-btn icon-btn-sm" aria-label="Close import dialog" onClick={onClose}><X size={16} /></button>
        </div>
        <div className="field">
          <label className="field-label" htmlFor="skill-json">Skill JSON</label>
          <textarea
            id="skill-json"
            className="input mono"
            rows={10}
            value={text}
            onChange={(e) => setText(e.target.value)}
            placeholder={'{\n  "name": "My skill",\n  "instructions": "…"\n}'}
            style={{ height: "auto", minHeight: 180, paddingTop: 8 }}
          />
        </div>
        <div className="row gap-8">
          <button className="btn btn-primary" onClick={run} disabled={busy}>
            {busy ? <span className="spinner" /> : <Upload size={13} />} Import
          </button>
          <button className="btn" onClick={onClose}>Cancel</button>
        </div>
      </div>
    </div>
  );
}
