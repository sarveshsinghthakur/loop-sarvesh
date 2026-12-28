"use client";

import React, { useCallback, useEffect, useState } from "react";
import {
  Mail, Search, PenLine, Send, Trash2, Sparkles, RefreshCw, FileText,
  CheckCircle2, Clock, Inbox, ShieldAlert, X, Eye, ChevronRight,
} from "lucide-react";
import { api, relTime } from "@/lib/api";
import { useApp } from "@/lib/store";

export default function EmailPage() {
  const app = useApp();
  const [tab, setTab] = useState<"inbox" | "drafts">("drafts");
  const [messages, setMessages] = useState<any[]>([]);
  const [query, setQuery] = useState("");
  const [msgLoading, setMsgLoading] = useState(false);
  const [msgError, setMsgError] = useState<string | null>(null);
  const [view, setView] = useState<any | null>(null);
  const [summary, setSummary] = useState<any | null>(null);
  const [summaryLoading, setSummaryLoading] = useState(false);

  const [drafts, setDrafts] = useState<any[]>([]);
  const [review, setReview] = useState<any | null>(null);
  const [compose, setCompose] = useState(false);
  const [form, setForm] = useState({ to: "", cc: "", subject: "", body: "" });
  const [llm, setLlm] = useState(false);
  const [instruction, setInstruction] = useState("");
  const [busy, setBusy] = useState(false);

  const loadDrafts = useCallback(async () => {
    try {
      setDrafts(await api<any[]>("/api/email/drafts"));
    } catch (e: any) {
      app.toast(e.message, "error");
    }
  }, [app]);

  useEffect(() => {
    loadDrafts();
  }, [loadDrafts]);

  const loadMessages = async (q = query) => {
    setMsgLoading(true);
    setMsgError(null);
    try {
      const res = await api<any>(`/api/email/messages?query=${encodeURIComponent(q)}&max_results=25`);
      setMessages(res.messages ?? []);
    } catch (e: any) {
      setMsgError(e.message);
      setMessages([]);
    } finally {
      setMsgLoading(false);
    }
  };

  const openMessage = async (m: any) => {
    setSummary(null);
    try {
      const full = await api(`/api/email/messages/${encodeURIComponent(m.id)}`);
      setView(full);
    } catch (e: any) {
      app.toast(e.message, "error");
    }
  };

  const summarize = async () => {
    if (!view) return;
    setSummaryLoading(true);
    setSummary(null);
    try {
      setSummary(await api(`/api/email/messages/${encodeURIComponent(view.id)}/summary`));
    } catch (e: any) {
      app.toast(e.message, "error");
    } finally {
      setSummaryLoading(false);
    }
  };

  const createDraft = async () => {
    if (!form.to.trim() || !form.subject.trim() || !form.body.trim()) {
      return app.toast("To, subject and body are required", "error");
    }
    setBusy(true);
    try {
      const res = await api("/api/email/drafts", { method: "POST", json: form });
      app.toast("Draft saved", "ok");
      setCompose(false);
      setForm({ to: "", cc: "", subject: "", body: "" });
      await loadDrafts();
      const d = await api(`/api/email/drafts/${res.id}`);
      setReview(d);
    } catch (e: any) {
      app.toast(e.message, "error");
    } finally {
      setBusy(false);
    }
  };

  const draftWithAI = async () => {
    if (!instruction.trim()) return app.toast("Describe the email to draft", "error");
    setBusy(true);
    try {
      const d = await api("/api/email/drafts/llm", { method: "POST", json: { instruction } });
      app.toast("AI draft created — review before sending", "ok");
      setLlm(false);
      setInstruction("");
      await loadDrafts();
      setReview(d);
    } catch (e: any) {
      app.toast(e.message, "error");
    } finally {
      setBusy(false);
    }
  };

  const sendDraft = async (d: any) => {
    if (!confirm(`Send this email to ${d.to}?\n\nSubject: ${d.subject}`)) return;
    setBusy(true);
    try {
      await api(`/api/email/drafts/${d.id}/send`, { method: "POST" });
      app.toast(`Email sent to ${d.to}`, "ok");
      setReview(null);
      await loadDrafts();
    } catch (e: any) {
      app.toast(e.message, "error");
    } finally {
      setBusy(false);
    }
  };

  const removeDraft = async (d: any) => {
    if (!confirm("Delete this draft?")) return;
    try {
      await api(`/api/email/drafts/${d.id}`, { method: "DELETE" });
      loadDrafts();
    } catch (e: any) {
      app.toast(e.message, "error");
    }
  };

  return (
    <>
      <div className="topbar">
        <div>
          <div className="topbar-title">Email Agent</div>
          <div className="topbar-sub">Draft, review and send via Gmail · sending always requires explicit approval</div>
        </div>
        <div className="row gap-8">
          <button className="btn" onClick={loadDrafts}><RefreshCw size={13} /> Refresh</button>
          <button className="btn" onClick={() => { setLlm(true); setCompose(false); }}><Sparkles size={13} /> Draft with AI</button>
          <button className="btn btn-primary" onClick={() => { setCompose(true); setLlm(false); }}><PenLine size={13} /> New draft</button>
        </div>
      </div>

      <div className="workspace">
        <div className="workspace-pad">
          <div className="tabs">
            <button className={`tab ${tab === "drafts" ? "active" : ""}`} onClick={() => setTab("drafts")}>Drafts ({drafts.length})</button>
            <button className={`tab ${tab === "inbox" ? "active" : ""}`} onClick={() => { setTab("inbox"); if (!messages.length && !msgError) loadMessages(); }}>Inbox</button>
          </div>

          {tab === "drafts" && (
            drafts.length === 0 ? (
              <div className="empty-state">
                <div className="empty-icon"><Mail size={20} /></div>
                <div className="strong" style={{ color: "var(--text)" }}>No drafts</div>
                <div className="small mt-8">Create a draft manually or ask the AI to write one. Nothing is sent without your approval.</div>
                <button className="btn btn-primary mt-16" onClick={() => setCompose(true)}><PenLine size={13} /> New draft</button>
              </div>
            ) : (
              <div style={{ display: "flex", flexDirection: "column", gap: 8 }}>
                {drafts.map((d) => (
                  <div key={d.id} className="card card-interactive" style={{ padding: 13 }}>
                    <div className="row-between wrap">
                      <button
                        type="button"
                        className="grow"
                        style={{ background: "none", border: "none", color: "var(--text)", textAlign: "left", cursor: "pointer", minWidth: 0 }}
                        onClick={() => setReview(d)}
                      >
                        <div className="row gap-8">
                          <span className={`badge tiny ${d.status === "sent" ? "badge-ok" : "badge-medium"}`}>
                            {d.status === "sent" ? <CheckCircle2 size={9} /> : <Clock size={9} />} {d.status}
                          </span>
                          <span className="strong small truncate">{d.subject || "(no subject)"}</span>
                        </div>
                        <div className="tiny faint truncate" style={{ marginTop: 4 }}>To: {d.to} · {relTime(d.sent_at || d.created_at)}</div>
                      </button>
                      <div className="row gap-4">
                        {d.status !== "sent" && (
                          <button className="btn btn-sm btn-primary" onClick={() => setReview(d)}><Eye size={11} /> Review</button>
                        )}
                        <button type="button" className="icon-btn icon-btn-sm" style={{ color: "var(--error)" }} aria-label={`Delete draft ${d.subject || "(no subject)"}`} title="Delete draft" onClick={() => removeDraft(d)}><Trash2 size={14} /></button>
                      </div>
                    </div>
                  </div>
                ))}
              </div>
            )
          )}

          {tab === "inbox" && (
            <>
              <div className="row gap-8" style={{ marginBottom: 14 }}>
                <div style={{ position: "relative", flex: 1, maxWidth: 460 }}>
                  <Search size={14} style={{ position: "absolute", left: 10, top: 10, color: "var(--text-faint)" }} />
                  <input className="input" style={{ paddingLeft: 30 }} placeholder="Search Gmail… e.g. from:alice is:unread" value={query} onChange={(e) => setQuery(e.target.value)} onKeyDown={(e) => e.key === "Enter" && loadMessages()} />
                </div>
                <button className="btn" onClick={() => loadMessages()} disabled={msgLoading}>{msgLoading ? <span className="spinner" /> : <Search size={13} />} Search</button>
              </div>

              {msgError ? (
                <div className="card" style={{ borderColor: "color-mix(in srgb, var(--warn) 40%, var(--border))" }}>
                  <div className="row gap-8" style={{ marginBottom: 6 }}>
                    <ShieldAlert size={15} style={{ color: "var(--warn)" }} />
                    <span className="strong small">Gmail not connected</span>
                  </div>
                  <div className="small muted" style={{ lineHeight: 1.6 }}>{msgError}</div>
                </div>
              ) : msgLoading ? (
                <div className="row gap-8 muted small"><span className="spinner" /> Loading messages…</div>
              ) : messages.length === 0 ? (
                <div className="empty-state">
                  <div className="empty-icon"><Inbox size={20} /></div>
                  <div className="muted">No messages loaded. Connect Gmail and search.</div>
                </div>
              ) : (
                <div className="card" style={{ padding: 0, overflow: "hidden" }}>
                  {messages.map((m) => (
                    <button
                      key={m.id}
                      className="row-between"
                      style={{ width: "100%", padding: "11px 14px", background: "transparent", border: "none", borderBottom: "1px solid var(--border)", color: "var(--text)", cursor: "pointer", textAlign: "left" }}
                      onClick={() => openMessage(m)}
                    >
                      <div style={{ minWidth: 0 }}>
                        <div className="small strong truncate">{m.from || "(unknown sender)"}</div>
                        <div className="small muted truncate">{m.subject || "(no subject)"}</div>
                        <div className="tiny faint truncate">{m.snippet}</div>
                      </div>
                      <div className="row gap-4" style={{ flexShrink: 0 }}>
                        <span className="tiny faint">{m.date ? relTime(m.date) : ""}</span>
                        <ChevronRight size={13} style={{ color: "var(--text-faint)" }} />
                      </div>
                    </button>
                  ))}
                </div>
              )}
            </>
          )}
        </div>
      </div>

      {/* Compose modal */}
      {compose && (
        <div className="modal-backdrop" onClick={() => setCompose(false)}>
          <div className="modal" style={{ maxWidth: 620 }} onClick={(e) => e.stopPropagation()}>
            <div className="modal-title">
              <span className="row gap-8"><PenLine size={18} /> New draft</span>
              <button type="button" className="icon-btn icon-btn-sm" aria-label="Close new draft dialog" onClick={() => setCompose(false)}><X size={16} /></button>
            </div>
            <div className="grid grid-2">
              <div className="field"><label className="field-label">To</label><input className="input" value={form.to} onChange={(e) => setForm({ ...form, to: e.target.value })} placeholder="person@example.com" /></div>
              <div className="field"><label className="field-label">Cc (optional)</label><input className="input" value={form.cc} onChange={(e) => setForm({ ...form, cc: e.target.value })} /></div>
            </div>
            <div className="field"><label className="field-label">Subject</label><input className="input" value={form.subject} onChange={(e) => setForm({ ...form, subject: e.target.value })} /></div>
            <div className="field"><label className="field-label">Body</label><textarea className="textarea" rows={8} value={form.body} onChange={(e) => setForm({ ...form, body: e.target.value })} placeholder="Write your message…" /></div>
            <div className="tiny faint" style={{ marginBottom: 12 }}>Saving creates a draft only. You will review it and explicitly approve sending.</div>
            <div className="row gap-8">
              <button className="btn btn-primary" onClick={createDraft} disabled={busy}>{busy ? <span className="spinner" /> : <PenLine size={13} />} Save draft</button>
              <button className="btn" onClick={() => setCompose(false)}>Cancel</button>
            </div>
          </div>
        </div>
      )}

      {/* AI draft modal */}
      {llm && (
        <div className="modal-backdrop" onClick={() => setLlm(false)}>
          <div className="modal" style={{ maxWidth: 560 }} onClick={(e) => e.stopPropagation()}>
            <div className="modal-title">
              <span className="row gap-8"><Sparkles size={18} /> Draft with AI</span>
              <button type="button" className="icon-btn icon-btn-sm" aria-label="Close AI draft dialog" onClick={() => setLlm(false)}><X size={16} /></button>
            </div>
            <div className="field">
              <label className="field-label">What should the email say?</label>
              <textarea className="textarea" rows={5} value={instruction} onChange={(e) => setInstruction(e.target.value)} placeholder="Write a polite email to my manager asking for Friday off, mentioning I'll finish the report first." />
              <div className="tiny faint" style={{ marginTop: 4 }}>The agent produces a draft (To / Subject / Body) saved for review. It does not send.</div>
            </div>
            <div className="row gap-8">
              <button className="btn btn-primary" onClick={draftWithAI} disabled={busy || !instruction.trim()}>{busy ? <span className="spinner" /> : <Sparkles size={13} />} Generate draft</button>
              <button className="btn" onClick={() => setLlm(false)}>Cancel</button>
            </div>
          </div>
        </div>
      )}

      {/* Draft review + approval modal */}
      {review && (
        <div className="modal-backdrop" onClick={() => setReview(null)}>
          <div className="modal" style={{ maxWidth: 620 }} onClick={(e) => e.stopPropagation()}>
            <div className="modal-title">
              <span className="row gap-8"><Mail size={18} /> Review draft</span>
              <button type="button" className="icon-btn icon-btn-sm" aria-label="Close draft review dialog" onClick={() => setReview(null)}><X size={16} /></button>
            </div>
            <div className="field"><div className="field-label">To</div><div className="mono small">{review.to || "—"}{review.cc ? ` · cc ${review.cc}` : ""}</div></div>
            <div className="field"><div className="field-label">Subject</div><div className="strong">{review.subject || "(no subject)"}</div></div>
            <div className="field"><div className="field-label">Body</div><pre className="code" style={{ whiteSpace: "pre-wrap", fontFamily: "inherit", fontSize: 13, maxHeight: 240, overflow: "auto" }}>{review.body}</pre></div>
            {review.status === "sent" ? (
              <div className="card" style={{ padding: 12, borderColor: "var(--line-strong)" }}>
                <div className="row gap-8"><CheckCircle2 size={14} style={{ color: "var(--ok)" }} /><span className="small" style={{ color: "var(--ok)" }}>Sent {relTime(review.sent_at)}</span></div>
              </div>
            ) : (
              <>
                <div className="card" style={{ padding: 11, marginBottom: 12, borderColor: "color-mix(in srgb, var(--warn) 40%, var(--border))" }}>
                  <div className="row gap-8"><ShieldAlert size={14} style={{ color: "var(--warn)" }} /><span className="small muted">This action sends an email from your Gmail account and cannot be undone. Approve only if you reviewed the recipient and content.</span></div>
                </div>
                <div className="row gap-8">
                  <button className="btn btn-primary" onClick={() => sendDraft(review)} disabled={busy}>{busy ? <span className="spinner" /> : <Send size={13} />} Approve &amp; send</button>
                  <button className="btn" onClick={() => setReview(null)}>Cancel</button>
                </div>
              </>
            )}
          </div>
        </div>
      )}

      {/* Message view modal */}
      {view && (
        <div className="modal-backdrop" onClick={() => setView(null)}>
          <div className="modal" style={{ maxWidth: 660 }} onClick={(e) => e.stopPropagation()}>
            <div className="modal-title">
              <span className="row gap-8"><FileText size={18} /> {view.subject || "(no subject)"}</span>
              <button type="button" className="icon-btn icon-btn-sm" aria-label="Close message dialog" onClick={() => setView(null)}><X size={16} /></button>
            </div>
            <div className="small muted" style={{ marginBottom: 4 }}>From: <span className="mono">{view.from}</span></div>
            <div className="small muted" style={{ marginBottom: 10 }}>To: <span className="mono">{view.to}</span> · {view.date ? new Date(view.date).toLocaleString() : ""}</div>
            <div className="row gap-8" style={{ marginBottom: 12 }}>
              <button className="btn btn-sm" onClick={summarize} disabled={summaryLoading}>{summaryLoading ? <span className="spinner" /> : <Sparkles size={11} />} Summarize with AI</button>
            </div>
            {summary && (
              <div className="card" style={{ padding: 12, marginBottom: 12, background: "var(--bg)" }}>
                <div className="tiny faint" style={{ marginBottom: 5 }}>AI SUMMARY</div>
                <div className="small" style={{ whiteSpace: "pre-wrap", lineHeight: 1.6 }}>{summary.summary}</div>
              </div>
            )}
            <pre className="code" style={{ whiteSpace: "pre-wrap", fontFamily: "inherit", fontSize: 13, maxHeight: 320, overflow: "auto" }}>{view.body}</pre>
          </div>
        </div>
      )}
    </>
  );
}
