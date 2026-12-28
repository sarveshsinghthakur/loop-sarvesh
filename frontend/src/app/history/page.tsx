"use client";

import React, { useCallback, useEffect, useState } from "react";
import { useRouter } from "next/navigation";
import { Search, MessageSquare, Trash2, Archive, ArchiveRestore, Pencil, Check, X, Clock } from "lucide-react";
import { api, relTime } from "@/lib/api";
import { useApp } from "@/lib/store";

export default function HistoryPage() {
  const app = useApp();
  const router = useRouter();
  const [list, setList] = useState<any[]>([]);
  const [q, setQ] = useState("");
  const [archived, setArchived] = useState(false);
  const [editing, setEditing] = useState<string | null>(null);
  const [titleDraft, setTitleDraft] = useState("");
  const [loading, setLoading] = useState(true);

  const load = useCallback(async () => {
    setLoading(true);
    try {
      const params = new URLSearchParams({ archived: String(archived) });
      if (q.trim()) params.set("q", q.trim());
      setList(await api(`/api/chat/conversations?${params}`));
    } catch (e: any) {
      app.toast(e.message, "error");
    } finally {
      setLoading(false);
    }
  }, [q, archived, app]);

  useEffect(() => {
    load();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [archived]);

  useEffect(() => {
    const onChanged = () => load();
    window.addEventListener("loop:conversations-changed", onChanged);
    return () => window.removeEventListener("loop:conversations-changed", onChanged);
  }, [load]);

  const rename = async (id: string) => {
    if (!titleDraft.trim()) return setEditing(null);
    try {
      await api(`/api/chat/conversations/${id}`, { method: "PATCH", json: { title: titleDraft.trim() } });
      setEditing(null);
      load();
    } catch (e: any) {
      app.toast(e.message, "error");
    }
  };

  const archive = async (c: any) => {
    try {
      await api(`/api/chat/conversations/${c.id}`, { method: "PATCH", json: { archived: !c.archived } });
      app.toast(c.archived ? "Restored" : "Archived", "ok");
      load();
    } catch (e: any) {
      app.toast(e.message, "error");
    }
  };

  const remove = async (c: any) => {
    if (!confirm(`Delete "${c.title}"? This cannot be undone.`)) return;
    try {
      await api(`/api/chat/conversations/${c.id}`, { method: "DELETE" });
      if (app.conversationId === c.id) {
        app.setConversationId(null);
        app.setConversationTitle("");
      }
      app.toast("Deleted", "ok");
      load();
    } catch (e: any) {
      app.toast(e.message, "error");
    }
  };

  const open = (c: any) => {
    app.setConversationId(c.id);
    app.setConversationTitle(c.title);
    app.setAgent(c.agent || "assistant");
    router.push("/");
  };

  return (
    <>
      <div className="topbar">
        <div>
          <div className="topbar-title">Chat History</div>
          <div className="topbar-sub">Persistent conversations stored locally</div>
        </div>
      </div>
      <div className="workspace">
        <div className="workspace-pad">
          <div className="row gap-8" style={{ marginBottom: 14 }}>
            <div style={{ position: "relative", flex: 1, maxWidth: 420 }}>
              <Search size={14} style={{ position: "absolute", left: 10, top: 10, color: "var(--text-faint)" }} />
              <input className="input" style={{ paddingLeft: 30 }} placeholder="Search conversations…" value={q} onChange={(e) => setQ(e.target.value)} onKeyDown={(e) => e.key === "Enter" && load()} />
            </div>
            <button className="btn" onClick={load}>Search</button>
            <div className="grow" />
            <button className={`btn ${!archived ? "btn-primary" : ""}`} onClick={() => setArchived(false)}>Active</button>
            <button className={`btn ${archived ? "btn-primary" : ""}`} onClick={() => setArchived(true)}>Archived</button>
          </div>

          {loading ? (
            <div className="muted row gap-8"><span className="spinner" /> Loading…</div>
          ) : list.length === 0 ? (
            <div className="empty-state">
              <div className="empty-icon"><MessageSquare size={20} /></div>
              <div className="strong" style={{ color: "var(--text)" }}>No conversations {archived ? "archived" : "yet"}</div>
              <div className="small mt-8">Start a chat and it will show up here.</div>
            </div>
          ) : (
            <div style={{ display: "flex", flexDirection: "column", gap: 8 }}>
              {list.map((c) => (
                <div key={c.id} className="card card-interactive" style={{ padding: 13 }}>
                  <div className="row-between wrap">
                    <div className="row gap-8 grow" style={{ minWidth: 0 }}>
                      <div className="empty-icon" style={{ width: 36, height: 36, borderRadius: 14, margin: 0, flexShrink: 0 }}>
                        <MessageSquare size={15} />
                      </div>
                      <div className="grow" style={{ minWidth: 0 }}>
                        {editing === c.id ? (
                          <div className="row gap-4">
                            <input className="input" autoFocus value={titleDraft} onChange={(e) => setTitleDraft(e.target.value)} onKeyDown={(e) => e.key === "Enter" && rename(c.id)} style={{ padding: "4px 8px" }} />
                            <button type="button" className="icon-btn icon-btn-sm" onClick={() => rename(c.id)} aria-label="Save title" title="Save title"><Check size={14} /></button>
                            <button type="button" className="icon-btn icon-btn-sm" onClick={() => setEditing(null)} aria-label="Cancel rename" title="Cancel"><X size={14} /></button>
                          </div>
                        ) : (
                          <button className="strong truncate" style={{ background: "none", border: "none", color: "var(--text)", cursor: "pointer", padding: 0, fontSize: 13.5, textAlign: "left" }} onClick={() => open(c)}>
                            {c.title || "Untitled"}
                          </button>
                        )}
                        <div className="row gap-8 tiny faint mt-8" style={{ marginTop: 3 }}>
                          <span className="badge" style={{ padding: "0 6px" }}>{c.agent}</span>
                          {c.model && <span className="mono">{c.model}</span>}
                          <span className="row gap-4"><Clock size={10} /> {relTime(c.updated_at)}</span>
                        </div>
                      </div>
                    </div>
                    <div className="row gap-4">
                      <button type="button" className="icon-btn icon-btn-sm" aria-label="Rename conversation" title="Rename" onClick={() => { setEditing(c.id); setTitleDraft(c.title); }}><Pencil size={14} /></button>
                      <button type="button" className="icon-btn icon-btn-sm" aria-label={c.archived ? "Restore conversation" : "Archive conversation"} title={c.archived ? "Restore" : "Archive"} onClick={() => archive(c)}>{c.archived ? <ArchiveRestore size={14} /> : <Archive size={14} />}</button>
                      <button type="button" className="icon-btn icon-btn-sm" aria-label="Delete conversation" title="Delete" onClick={() => remove(c)} style={{ color: "var(--error)" }}><Trash2 size={14} /></button>
                    </div>
                  </div>
                </div>
              ))}
            </div>
          )}
        </div>
      </div>
    </>
  );
}
