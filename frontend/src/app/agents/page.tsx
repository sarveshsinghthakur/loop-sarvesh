"use client";

import React, { useEffect, useState } from "react";
import { Bot, Wrench, ShieldCheck, Lock, Unlock, Globe } from "lucide-react";
import { api } from "@/lib/api";
import { useApp } from "@/lib/store";

export default function AgentsPage() {
  const app = useApp();
  const [tools, setTools] = useState<any[]>([]);

  useEffect(() => {
    api<any[]>("/api/agents/tools").then(setTools).catch(() => {});
  }, []);

  return (
    <>
      <div className="topbar">
        <div>
          <div className="topbar-title">AI Agents</div>
          <div className="topbar-sub">Choose an agent persona · every action goes through the registered tool registry</div>
        </div>
      </div>
      <div className="workspace">
        <div className="workspace-pad">
          <div className="grid grid-2" style={{ marginBottom: 26 }}>
            {app.agents.map((a) => (
              <button
                key={a.id}
                className="card card-interactive"
                style={{
                  textAlign: "left", cursor: "pointer",
                  borderColor: app.agent === a.id ? "color-mix(in srgb, var(--accent) 55%, var(--border))" : undefined,
                  background: app.agent === a.id ? "color-mix(in srgb, var(--accent) 6%, var(--bg-elev))" : undefined,
                }}
                onClick={() => {
                  app.setAgent(a.id);
                  app.toast(`Active agent: ${a.name}`, "ok");
                }}
              >
                <div className="row gap-8" style={{ marginBottom: 8 }}>
                  <div className="empty-icon" style={{ width: 36, height: 36, borderRadius: 14, margin: 0 }}><Bot size={17} /></div>
                  <div>
                    <div className="strong" style={{ fontSize: 14 }}>{a.name}</div>
                    <div className="tiny faint mono">{a.id}</div>
                  </div>
                  {app.agent === a.id && <span className="badge badge-ok" style={{ marginLeft: "auto" }}>active</span>}
                </div>
                <div className="muted small" style={{ lineHeight: 1.55 }}>{a.description}</div>
              </button>
            ))}
          </div>

          <div className="row gap-8" style={{ marginBottom: 12 }}>
            <Wrench size={16} style={{ color: "var(--accent)" }} />
            <div className="page-title" style={{ fontSize: 16, margin: 0 }}>Registered tools</div>
            <span className="badge">{tools.length}</span>
          </div>
          <p className="page-desc">The agent can only act through these tools. Each declares its permissions, timeout, and whether it requires approval or modifies external data.</p>

          <div className="grid grid-2">
            {tools.map((t) => (
              <div key={t.name} className="card">
                <div className="row-between" style={{ marginBottom: 6 }}>
                  <div className="row gap-8">
                    <ShieldCheck size={15} style={{ color: "var(--accent)" }} />
                    <span className="strong mono">{t.name}</span>
                  </div>
                  <div className="row gap-4">
                    {t.requires_approval || t.modifies_external ? (
                      <span className="badge badge-medium"><Lock size={10} /> approval</span>
                    ) : (
                      <span className="badge badge-ok"><Unlock size={10} /> auto</span>
                    )}
                  </div>
                </div>
                <div className="muted small" style={{ lineHeight: 1.5, marginBottom: 9 }}>{t.description}</div>
                <div className="row wrap gap-4">
                  {(t.permissions ?? []).map((p: string) => (
                    <span key={p} className="badge tiny mono">{p}</span>
                  ))}
                  <span className="badge tiny">timeout {t.timeout_s}s</span>
                  {t.modifies_external && <span className="badge tiny badge-medium"><Globe size={10} /> modifies external</span>}
                </div>
                {t.input_schema?.properties && Object.keys(t.input_schema.properties).length > 0 && (
                  <div className="mt-8">
                    <div className="tiny faint" style={{ marginBottom: 4 }}>INPUT</div>
                    <pre className="code" style={{ fontSize: 11 }}>{JSON.stringify(t.input_schema, null, 1)}</pre>
                  </div>
                )}
              </div>
            ))}
          </div>
        </div>
      </div>
    </>
  );
}
