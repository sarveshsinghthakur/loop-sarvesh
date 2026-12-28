"use client";

import React, { useCallback, useEffect, useRef, useState } from "react";
import ReactMarkdown from "react-markdown";
import remarkGfm from "remark-gfm";
import {
  Send, Paperclip, Square, Copy, Check, RefreshCw, Sparkles,
  FileText, X, Trash2, Wrench, Terminal, CornerDownLeft,
  Code, Search, ListChecks, Zap, Shield, Mail, GitBranch, Pencil,
} from "lucide-react";
import { api, fmtBytes, streamChat, uploadFiles } from "@/lib/api";
import { useApp } from "@/lib/store";

type SlashCommand = { name: string; usage: string; description: string };

type Msg = {
  id: string;
  role: "user" | "assistant" | "system";
  content: string;
  attachments?: any[];
  model?: string;
  streaming?: boolean;
  error?: boolean;
  command?: boolean;
  tool_events?: any[];
};

const SUGGESTIONS = [
  { title: "Scan a folder", text: "Scan the Downloads project folder for malicious files and vulnerabilities.", agent: "security", icon: Shield },
  { title: "Explain latest scan", text: "Summarize the findings from my most recent security scan.", agent: "security", icon: Search },
  { title: "Remediation advice", text: "Which findings from my last scan can be safely auto-remediated, and how?", agent: "security", icon: Wrench },
  { title: "Summarize unread email", text: "Summarize my unread emails and highlight anything urgent.", agent: "email", icon: Mail },
];

const HERO_CHIPS = [
  { label: "Code", prefix: "Write code for ", icon: Code },
  { label: "Search", prefix: "Search my files for ", icon: Search },
  { label: "Analyze", prefix: "Analyze this and explain the risks: ", icon: ListChecks },
  { label: "Plan", prefix: "Make a step-by-step plan for ", icon: Sparkles },
  { label: "Automate", prefix: "Automate this workflow: ", icon: Zap },
];

export default function ChatPage() {
  const app = useApp();
  const [messages, setMessages] = useState<Msg[]>([]);
  const [input, setInput] = useState("");
  const [sending, setSending] = useState(false);
  const [attachments, setAttachments] = useState<any[]>([]);
  const [uploading, setUploading] = useState(false);
  const [dragOver, setDragOver] = useState(false);
  const [pendingProposal, setPendingProposal] = useState<any[] | null>(null);
  const [pendingMessage, setPendingMessage] = useState<string>("");
  const abortRef = useRef<AbortController | null>(null);
  const scrollRef = useRef<HTMLDivElement>(null);
  const taRef = useRef<HTMLTextAreaElement>(null);
  const fileRef = useRef<HTMLInputElement>(null);
  const convRef = useRef<string | null>(null);
  const [commands, setCommands] = useState<SlashCommand[]>([]);
  const [cmdIdx, setCmdIdx] = useState(0);
  const [cmdDismissed, setCmdDismissed] = useState(false);
  const [editingId, setEditingId] = useState<string | null>(null);

  // Shared slash-command catalog from the backend (same commands as the CLI).
  useEffect(() => {
    api<{ commands: SlashCommand[] }>("/api/commands")
      .then((res) => setCommands(res.commands ?? []))
      .catch(() => {});
  }, []);

  // First run with no data yet: let the user pick local storage or Neon first.
  useEffect(() => {
    api<any>("/api/storage")
      .then((st) => {
        if (st?.needs_choice) window.location.replace("/setup");
      })
      .catch(() => {});
  }, []);

  const slashQuery = input.startsWith("/") && !input.includes(" ") && !input.includes("\n")
    ? input.slice(1).toLowerCase()
    : "";
  const slashOpen = input.startsWith("/") && !input.includes(" ") && !input.includes("\n") && !cmdDismissed;
  const slashMatches = slashOpen
    ? commands.filter((c) => c.name.startsWith(slashQuery) || c.name.includes(slashQuery))
    : [];

  useEffect(() => {
    setCmdIdx(0);
  }, [slashQuery]);

  const chooseCommand = (name: string) => {
    setInput(`/${name} `);
    setCmdDismissed(false);
    requestAnimationFrame(() => taRef.current?.focus());
  };

  // Auto-resize the borderless composer textarea as its content changes.
  useEffect(() => {
    const ta = taRef.current;
    if (!ta) return;
    ta.style.height = "auto";
    ta.style.height = Math.min(ta.scrollHeight, 200) + "px";
  }, [input]);

  // load conversation when selected
  useEffect(() => {
    convRef.current = app.conversationId;
    if (!app.conversationId) {
      setMessages([]);
      return;
    }
    let alive = true;
    (async () => {
      try {
        const c = await api(`/api/chat/conversations/${app.conversationId}`);
        if (!alive) return;
        setMessages(
          (c.messages ?? [])
            .filter((m: any) => m.role === "user" || m.role === "assistant")
            .map((m: any) => ({
              id: m.id,
              role: m.role,
              content: m.content,
              attachments: m.attachments,
              model: m.model,
              error:
                typeof m.content === "string" &&
                /^(I couldn't reach the AI model:|Agent error:)/.test(m.content),
            })),
        );
      } catch (e: any) {
        app.toast(e.message, "error");
      }
    })();
    return () => {
      alive = false;
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [app.conversationId]);

  // new chat event from sidebar
  useEffect(() => {
    const onNew = () => {
      if (sending) abortRef.current?.abort();
      setMessages([]);
      setInput("");
      setAttachments([]);
      setPendingProposal(null);
      setEditingId(null);
      setSending(false);
      taRef.current?.focus();
    };
    const onFocus = () => taRef.current?.focus();
    window.addEventListener("loop:new-chat", onNew);
    window.addEventListener("loop:focus-composer", onFocus);
    return () => {
      window.removeEventListener("loop:new-chat", onNew);
      window.removeEventListener("loop:focus-composer", onFocus);
    };
  }, [sending]);

  const scrollBottom = useCallback(() => {
    requestAnimationFrame(() => {
      const el = scrollRef.current;
      if (el) el.scrollTop = el.scrollHeight;
    });
  }, []);

  useEffect(scrollBottom, [messages, scrollBottom]);

  const upload = async (files: File[]) => {
    if (!files.length) return;
    setUploading(true);
    try {
      app.toast(`Uploading ${files.length} file(s)…`, "info");
      const res = await uploadFiles("/api/files/upload-batch", files);
      setAttachments((a) => [...a, ...res.files]);
    } catch (e: any) {
      app.toast(`Upload failed: ${e.message}`, "error");
    } finally {
      setUploading(false);
    }
  };

  // Slash commands execute against the shared backend command service — the
  // exact same handlers the CLI uses — so model/provider/MCP/memory changes
  // apply everywhere and the GUI state refreshes from the result.
  const runCommand = async (text: string) => {
    const userMsg: Msg = { id: crypto.randomUUID(), role: "user", content: text };
    setMessages((prev) => [...prev, userMsg]);
    scrollBottom();
    try {
      const res = await api<any>("/api/commands/execute", {
        method: "POST",
        json: { text, conversation_id: app.conversationId },
      });
      if (res.refresh?.includes("providers")) {
        await app.refreshProviders();
      }
      if (res.active) app.applySelection(res.active);
      if (res.clear) {
        clearConversation();
        app.toast(res.output || "Chat context cleared.", "ok");
        return;
      }
      setMessages((prev) => [
        ...prev,
        {
          id: crypto.randomUUID(),
          role: "assistant",
          content: res.output || (res.ok ? "Done." : "Command failed."),
          command: true,
          error: !res.ok,
        },
      ]);
      if (res.ok) app.toast("Command completed", "ok");
      else app.toast((res.output || "Command failed").slice(0, 140), "error");
    } catch (e: any) {
      setMessages((prev) => [
        ...prev,
        { id: crypto.randomUUID(), role: "assistant", command: true, error: true, content: e?.message ?? "Command failed." },
      ]);
      app.toast(e?.message ?? "Command failed", "error");
    }
  };

  const send = async (overrideText?: string) => {
    const text = (overrideText ?? input).trim();
    if (!text || sending) return;
    if (!overrideText && text === input.trim()) setInput("");
    if (text.startsWith("/")) {
      setCmdDismissed(true);
      await runCommand(text);
      return;
    }
    setCmdDismissed(false);
    const userMsg: Msg = { id: crypto.randomUUID(), role: "user", content: text, attachments: attachments.length ? [...attachments] : undefined };
    const assistantId = crypto.randomUUID();
    const history = [...messages, userMsg];
    setMessages([...history, { id: assistantId, role: "assistant", content: "", streaming: true, tool_events: [] }]);
    setAttachments([]);
    setSending(true);
    setPendingProposal(null);
    scrollBottom();

    const controller = new AbortController();
    abortRef.current = controller;

    try {
      const final = await streamChat(
        { conversation_id: app.conversationId, provider_id: app.providerId, model: app.model || null, agent: app.agent, message: text, attachments: userMsg.attachments ?? [] },
        {
          onToken: (t) => {
            setMessages((prev) => prev.map((m) => (m.id === assistantId ? { ...m, content: m.content + t } : m)));
          },
          onTool: (ev) => {
            setMessages((prev) =>
              prev.map((m) => (m.id === assistantId ? { ...m, tool_events: [...(m.tool_events ?? []), ev] } : m)),
            );
            app.noteTool(ev.tool, ev.phase);
            if (ev.phase === "start") app.toast(`Running tool: ${ev.tool}`, "info");
          },
        },
        controller.signal,
      );
      app.setConversationId(final.conversation_id);
      convRef.current = final.conversation_id;
      setPendingMessage(text);
      setMessages((prev) =>
        prev.map((m) =>
          m.id === assistantId
            ? { ...m, content: final.content || "", streaming: false, model: final.model, error: final.status === "error" }
            : m,
        ),
      );
      if (final.status === "awaiting_approval") setPendingProposal(final.proposal ?? []);
      if (final.status === "error") app.toast(final.content?.slice(0, 140) ?? "Model error", "error");
      // refresh conversation list/title
      window.dispatchEvent(new CustomEvent("loop:conversations-changed"));
    } catch (e: any) {
      const aborted = e?.name === "AbortError";
      setMessages((prev) =>
        prev.map((m) =>
          m.id === assistantId
            ? { ...m, streaming: false, error: !aborted, content: aborted ? m.content + "  _(stopped)_" : (e?.message ?? "Request failed") }
            : m,
        ),
      );
      if (!aborted) app.toast(e?.message ?? "Request failed", "error");
    } finally {
      if (abortRef.current === controller) abortRef.current = null;
      setSending(false);
    }
  };

  const stop = () => {
    abortRef.current?.abort();
    setSending(false);
  };

  // Delete stored messages from position `keep` on, so a retry or an edited
  // prompt does not leave the old turn in the saved conversation.
  const trimFrom = async (keep: number) => {
    if (!app.conversationId) return;
    try {
      await api(`/api/chat/conversations/${app.conversationId}/trim`, { method: "POST", json: { keep } });
    } catch {
      // The saved copy stays; the visible chat is still correct.
    }
  };

  const regenerate = (assistantId?: string) => {
    if (sending || messages.length === 0) return;
    const start = assistantId ? messages.findIndex((m) => m.id === assistantId) : messages.length - 1;
    let userIdx = start < 0 ? messages.length - 1 : start;
    while (userIdx >= 0 && messages[userIdx].role !== "user") userIdx -= 1;
    if (userIdx < 0) return;
    const prompt = messages[userIdx].content;
    void trimFrom(userIdx);
    setMessages(messages.slice(0, userIdx));
    send(prompt);
  };

  const saveEdit = (id: string, text: string) => {
    const idx = messages.findIndex((m) => m.id === id);
    const next = text.trim();
    setEditingId(null);
    if (idx < 0 || !next) return;
    void trimFrom(idx);
    setMessages(messages.slice(0, idx));
    send(next);
  };

  const branchFrom = async (id: string) => {
    const idx = messages.findIndex((m) => m.id === id);
    if (idx < 0) return;
    if (!app.conversationId) {
      app.toast("Send a message first, then branch.", "info");
      return;
    }
    try {
      const conv = await api<any>(`/api/chat/conversations/${app.conversationId}/branch`, {
        method: "POST",
        json: { keep: idx + 1 },
      });
      window.dispatchEvent(new CustomEvent("loop:conversations-changed"));
      app.setConversationTitle(conv.title ?? "");
      app.setConversationId(conv.id);
      app.toast("Branched into a new chat", "ok");
    } catch (e: any) {
      app.toast(e?.message ?? "Could not branch this chat", "error");
    }
  };

  const deleteMessage = (id: string) => {
    const idx = messages.findIndex((m) => m.id === id);
    if (idx < 0) return;
    void trimFrom(idx);
    setMessages(messages.slice(0, idx));
    app.toast("Message removed", "ok");
  };

  const clearConversation = () => {
    abortRef.current?.abort();
    app.setConversationId(null);
    app.setConversationTitle("");
    setMessages([]);
    setPendingProposal(null);
    setSending(false);
  };

  const approveProposal = async () => {
    if (!pendingProposal) return;
    setSending(true);
    const approved = pendingProposal.map((p) => ({ tool: p.tool, args: p.args }));
    const assistantId = crypto.randomUUID();
    setMessages((prev) => [...prev, { id: assistantId, role: "assistant", content: "", streaming: true, tool_events: [] }]);
    setPendingProposal(null);
    try {
      const res = await api("/api/chat/run", {
        method: "POST",
        json: { conversation_id: app.conversationId, provider_id: app.providerId, model: app.model || null, agent: app.agent, message: pendingMessage || "Approved actions", approvals: approved, resume: true },
      });
      setMessages((prev) => prev.map((m) => (m.id === assistantId ? { ...m, content: res.content ?? "", streaming: false, error: res.status === "error" } : m)));
      if (res.status === "awaiting_approval") setPendingProposal(res.proposal ?? []);
    } catch (e: any) {
      app.toast(e.message, "error");
      setMessages((prev) => prev.filter((m) => m.id !== assistantId));
    } finally {
      setSending(false);
    }
  };

  const onKeyDown = (e: React.KeyboardEvent) => {
    if (slashOpen && slashMatches.length > 0) {
      if (e.key === "ArrowDown") {
        e.preventDefault();
        setCmdIdx((i) => (i + 1) % slashMatches.length);
        return;
      }
      if (e.key === "ArrowUp") {
        e.preventDefault();
        setCmdIdx((i) => (i - 1 + slashMatches.length) % slashMatches.length);
        return;
      }
      if (e.key === "Tab" || (e.key === "Enter" && !e.shiftKey && input.trim() !== `/${slashMatches[Math.min(cmdIdx, slashMatches.length - 1)].name}`)) {
        e.preventDefault();
        const pick = slashMatches[Math.min(cmdIdx, slashMatches.length - 1)];
        if (pick) chooseCommand(pick.name);
        return;
      }
      if (e.key === "Escape") {
        e.preventDefault();
        setCmdDismissed(true);
        return;
      }
    }
    if (e.key === "Enter" && !e.shiftKey) {
      e.preventDefault();
      send();
    }
  };

  const provider = app.providers.find((p) => p.id === app.providerId);
  const models = provider ? (provider.default_model ? [provider.default_model, ...(provider.fallback_model ? [provider.fallback_model] : [])] : []) : [];
  const lastUserIdx = messages.map((m) => m.role).lastIndexOf("user");

  return (
    <div
      className="chat-wrap"
      onDragOver={(e) => { e.preventDefault(); setDragOver(true); }}
      onDragLeave={() => setDragOver(false)}
      onDrop={(e) => {
        e.preventDefault();
        setDragOver(false);
        if (e.dataTransfer.files?.length) upload(Array.from(e.dataTransfer.files));
      }}
    >
      <div className="topbar">
        <div>
          <div className="topbar-title">{app.conversationTitle || "New conversation"}</div>
          <div className="topbar-sub">
            {app.agent} agent · <span className="mono">{provider?.name ?? "no provider"}</span>
            {provider && !provider.has_key && provider.auth_method !== "none" ? " · no API key" : ""}
          </div>
        </div>
        <div className="row gap-8">
          <select
            className="select chat-model-select"
            value={app.model}
            onChange={(e) => { const m = e.target.value; app.setModel(m); void app.persistSelection(app.providerId, m); }}
            aria-label="Model for this chat"
            title="Change model for this chat"
          >
            <option value="">{provider?.default_model || "default model"}</option>
            {models.filter((m) => m !== provider?.default_model).map((m) => (<option key={m} value={m}>{m}</option>))}
          </select>
          <span className="badge" title={app.connected ? "Live connection" : "Offline"}>
            <span className={`live-dot${app.connected ? "" : " off"}`} aria-hidden="true" />
            {app.connected ? "live" : "offline"}
          </span>
          <button
            type="button"
            className="icon-btn"
            onClick={clearConversation}
            disabled={messages.length === 0}
            aria-label="Clear conversation"
            title="Clear conversation"
          >
            <Trash2 size={16} />
          </button>
        </div>
      </div>

      <div className="chat-scroll" ref={scrollRef}>
        {messages.length === 0 ? (
          <div className="chat-inner" style={{ paddingTop: "4vh" }}>
            <div className="hero">
              <div className="hero-shapes" aria-hidden="true">
                <span className="shape shape-square shape-1" />
                <span className="shape shape-circle shape-2" />
                <span className="shape shape-square shape-dark shape-3" />
                <span className="shape shape-circle shape-4" />
              </div>
              <div className="hero-orb" aria-hidden="true"><Sparkles size={30} /></div>
              <div className="chat-empty-title">Welcome to LOOP</div>
              <div className="hero-sub">
                {app.providers.length === 0
                  ? "Add an AI provider first (AI Models), or run local scans from Security Scanner."
                  : "Your AI agent for code, files, security and automation. Ask anything, scan files, or start a workflow."}
              </div>
              <div className="hero-chips">
                {HERO_CHIPS.map((c) => {
                  const Icon = c.icon;
                  return (
                    <button
                      type="button"
                      key={c.label}
                      className="chip"
                      onClick={() => { setInput(c.prefix); setCmdDismissed(false); requestAnimationFrame(() => taRef.current?.focus()); }}
                    >
                      <Icon size={14} className="motion-icon" aria-hidden="true" />
                      {c.label}
                    </button>
                  );
                })}
              </div>
            </div>
            <div className="grid grid-2" style={{ marginTop: 8 }}>
              {SUGGESTIONS.map((s, i) => {
                const Icon = s.icon;
                return (
                  <button
                    type="button"
                    key={s.title}
                    className="suggestion-card anim-fade-up"
                    style={{ animationDelay: `${80 + i * 60}ms` }}
                    onClick={() => {
                      app.setAgent(s.agent);
                      send(s.text);
                    }}
                  >
                    <span className="suggestion-icon" aria-hidden="true"><Icon size={17} /></span>
                    <span>
                      <span className="strong" style={{ display: "block", marginBottom: 4, fontFamily: "var(--font-display)" }}>{s.title}</span>
                      <span className="muted small" style={{ display: "block", lineHeight: 1.55 }}>{s.text}</span>
                    </span>
                  </button>
                );
              })}
            </div>
            {app.providers.length === 0 && (
              <div className="card" style={{ marginTop: 16 }}>
                <div className="row-between wrap gap-12">
                  <div>
                    <div className="strong">No AI provider configured</div>
                    <div className="muted small" style={{ marginTop: 3 }}>Add a provider and API key to enable chat. Local scanners work without one.</div>
                  </div>
                  <a href="/models" className="btn btn-primary">Configure AI Models</a>
                </div>
              </div>
            )}
          </div>
        ) : (
          <div className="chat-inner">
            {messages.map((m, i) => (
              <MessageBubble
                key={m.id}
                m={m}
                editing={editingId === m.id}
                onStartEdit={() => setEditingId(m.id)}
                onCancelEdit={() => setEditingId(null)}
                onSaveEdit={(text) => saveEdit(m.id, text)}
                onRegenerate={() => regenerate(m.id)}
                canRegenerate={!sending && m.role === "assistant" && !m.command}
                onBranch={() => branchFrom(m.id)}
                onDelete={() => deleteMessage(m.id)}
                canEdit={!sending && m.role === "user" && i === lastUserIdx}
              />
            ))}
            {pendingProposal && (
              <div className="card" style={{ borderColor: "var(--line-strong)" }}>
                <div className="row gap-8" style={{ marginBottom: 8 }}>
                  <Wrench size={16} aria-hidden="true" />
                  <div className="strong" style={{ fontFamily: "var(--font-display)", fontSize: 15 }}>Approval required</div>
                </div>
                <div className="muted small" style={{ marginBottom: 12, lineHeight: 1.55 }}>This action modifies external data. Review it before approving:</div>
                {pendingProposal.map((p, i) => (
                  <div
                    key={i}
                    className="mono"
                    style={{ background: "var(--surface-soft)", border: "1px solid var(--line)", borderRadius: 14, padding: 12, marginBottom: 8 }}
                  >
                    <div className="strong">{p.tool}</div>
                    <div className="faint tiny" style={{ marginBottom: 4, fontFamily: "var(--font-body)" }}>{p.description}</div>
                    <pre style={{ margin: 0, whiteSpace: "pre-wrap", fontFamily: "inherit" }}>{JSON.stringify(p.args, null, 2)}</pre>
                  </div>
                ))}
                <div className="row gap-8 wrap">
                  <button type="button" className="btn btn-primary" onClick={approveProposal} disabled={sending}>Approve &amp; run</button>
                  <button type="button" className="btn" onClick={() => setPendingProposal(null)}>Deny</button>
                </div>
              </div>
            )}
          </div>
        )}
      </div>

      <div className="composer-wrap">
        <div className="composer">
          {slashOpen && (
            <div className="slash-menu" role="listbox" aria-label="Slash commands">
              <div className="slash-menu-head">
                <Terminal size={13} aria-hidden="true" />
                <span>Commands</span>
                <span className="slash-menu-hint"><kbd className="kbd">↑</kbd><kbd className="kbd">↓</kbd> navigate · <kbd className="kbd">Tab</kbd> complete · <kbd className="kbd">Enter</kbd> run</span>
              </div>
              {slashMatches.length === 0 ? (
                <div className="slash-empty">No commands match “/{slashQuery}”. Try <button type="button" className="slash-link" onMouseDown={(e) => e.preventDefault()} onClick={() => { setInput("/"); setCmdDismissed(false); }}>/help</button>.</div>
              ) : (
                slashMatches.map((c, i) => (
                  <button
                    type="button"
                    key={c.name}
                    role="option"
                    aria-selected={i === Math.min(cmdIdx, slashMatches.length - 1)}
                    className={`slash-item${i === Math.min(cmdIdx, slashMatches.length - 1) ? " active" : ""}`}
                    onMouseEnter={() => setCmdIdx(i)}
                    onMouseDown={(e) => { e.preventDefault(); chooseCommand(c.name); }}
                  >
                    <span className="slash-name">/{c.name}</span>
                    <span className="slash-desc">{c.description}</span>
                    <span className="slash-usage">{c.usage}</span>
                  </button>
                ))
              )}
            </div>
          )}
          {attachments.length > 0 && (
            <div className="row wrap gap-8" style={{ marginBottom: 10 }}>
              {attachments.map((a, i) => (
                <span key={i} className="badge">
                  <FileText size={12} aria-hidden="true" /> {a.name} · {fmtBytes(a.size)}
                  <button
                    type="button"
                    className="icon-btn icon-btn-sm"
                    style={{ width: 22, height: 22, marginLeft: 2, borderRadius: 6 }}
                    aria-label={`Remove attachment ${a.name}`}
                    onClick={() => setAttachments((prev) => prev.filter((_, j) => j !== i))}
                  >
                    <X size={11} />
                  </button>
                </span>
              ))}
            </div>
          )}
          <textarea
            ref={taRef}
            value={input}
            onChange={(e) => { setInput(e.target.value); setCmdDismissed(false); }}
            onKeyDown={onKeyDown}
            placeholder={dragOver ? "Drop files to upload…" : "Message LOOP... or type / for commands (Enter to send, Shift+Enter for newline)"}
            aria-label="Message LOOP"
            aria-autocomplete="list"
            aria-expanded={slashOpen && slashMatches.length > 0}
            rows={1}
          />
          <div className="composer-bar">
            <input ref={fileRef} type="file" multiple hidden onChange={(e) => { const fs = Array.from(e.target.files ?? []); upload(fs); e.target.value = ""; }} />
            <button
              type="button"
              className="icon-btn"
              onClick={() => fileRef.current?.click()}
              aria-label="Attach files"
              title="Attach files (uploaded to LOOP's controlled storage)"
            >
              {uploading ? <span className="spinner" /> : <Paperclip size={16} />}
            </button>
            <select className="select" value={app.agent} onChange={(e) => app.setAgent(e.target.value)} aria-label="Agent" title="Agent">
              {app.agents.map((a) => (<option key={a.id} value={a.id}>{a.name}</option>))}
            </select>
            <select className="select" value={app.providerId ?? ""} onChange={(e) => { const pid = e.target.value || null; app.setProviderId(pid); app.setModel(""); void app.persistSelection(pid, ""); }} aria-label="Provider" title="Provider">
              <option value="">No provider</option>
              {app.providers.map((p) => (<option key={p.id} value={p.id}>{p.name}{p.is_local ? " (local)" : ""}</option>))}
            </select>
            <select className="select" value={app.model} onChange={(e) => { const m = e.target.value; app.setModel(m); void app.persistSelection(app.providerId, m); }} aria-label="Model" title="Model">
              <option value="">default</option>
              {models.map((m) => (<option key={m} value={m}>{m}</option>))}
            </select>
            <div className="grow" />
            {sending ? (
              <button type="button" className="btn btn-danger composer-send" onClick={stop}>
                <Square size={12} fill="currentColor" /> Stop
              </button>
            ) : (
              <button type="button" className="btn btn-primary composer-send" onClick={() => send()} disabled={!input.trim() || uploading}>
                <Send size={14} /> Send
              </button>
            )}
          </div>
        </div>
        <div className="composer-foot">
          LOOP uses registered tools only · sensitive actions require approval · type <button type="button" className="slash-link" onClick={() => { setInput("/"); setCmdDismissed(false); taRef.current?.focus(); }}>/</button> for commands (same as CLI) · <kbd className="kbd">Ctrl+K</kbd> focuses the composer
        </div>
      </div>
    </div>
  );
}

type BubbleProps = {
  m: Msg;
  editing: boolean;
  canRegenerate: boolean;
  canEdit: boolean;
  onStartEdit: () => void;
  onCancelEdit: () => void;
  onSaveEdit: (text: string) => void;
  onRegenerate: () => void;
  onBranch: () => void;
  onDelete: () => void;
};

function MessageBubble({
  m, editing, canRegenerate, canEdit,
  onStartEdit, onCancelEdit, onSaveEdit, onRegenerate, onBranch, onDelete,
}: BubbleProps) {
  const [copied, setCopied] = useState(false);
  const [draft, setDraft] = useState(m.content);
  const editRef = useRef<HTMLTextAreaElement>(null);

  useEffect(() => {
    if (editing) {
      setDraft(m.content);
      requestAnimationFrame(() => {
        const ta = editRef.current;
        if (!ta) return;
        ta.focus();
        ta.style.height = "auto";
        ta.style.height = Math.min(ta.scrollHeight, 240) + "px";
      });
    }
  }, [editing, m.content]);

  const copy = async () => {
    try {
      await navigator.clipboard.writeText(m.content);
      setCopied(true);
      setTimeout(() => setCopied(false), 1400);
    } catch {}
  };
  const errBadge = m.error ? (m.command ? "failed" : /model/i.test(m.content) ? "model missing" : "error") : null;
  return (
    <div className={`msg msg-${m.role}${m.error ? " msg-error" : ""}${m.command ? " msg-command" : ""}`}>
      <div className="msg-avatar" aria-hidden="true">{m.command ? "›_" : m.role === "assistant" ? "L" : "You"}</div>
      <div className="msg-body">
        <div className="msg-top">
          <div className="msg-role">
            <span className="msg-label">{m.command ? "Command" : m.role === "assistant" ? "LOOP" : "You"}</span>
            {errBadge && <span className="badge-error-pill">{errBadge}</span>}
            {m.model && <span className="badge mono" style={{ fontSize: 11 }}>{m.model}</span>}
            {m.streaming && <span className="spinner" aria-label="Generating response" />}
          </div>
          <div className="msg-actions">
            {m.content && !m.streaming && (
              <button
                type="button"
                className="icon-btn"
                onClick={copy}
                aria-label={copied ? "Message copied" : "Copy message"}
                title={copied ? "Copied" : "Copy message"}
              >
                {copied ? <Check size={15} /> : <Copy size={15} />}
              </button>
            )}
            {canEdit && !editing && (
              <button type="button" className="icon-btn" onClick={onStartEdit} aria-label="Edit message" title="Edit and send again">
                <Pencil size={15} />
              </button>
            )}
            {canRegenerate && !editing && (
              <button type="button" className="icon-btn" onClick={onRegenerate} aria-label="Regenerate answer" title="Regenerate answer">
                <RefreshCw size={15} />
              </button>
            )}
            {!m.streaming && !editing && (
              <button type="button" className="icon-btn" onClick={onBranch} aria-label="Branch into a new chat" title="Branch into a new chat">
                <GitBranch size={15} />
              </button>
            )}
            {canEdit && !editing && (
              <button type="button" className="icon-btn" onClick={onDelete} aria-label="Delete message" title="Delete this message">
                <Trash2 size={15} />
              </button>
            )}
          </div>
        </div>
        {m.attachments && m.attachments.length > 0 && (
          <div className="row wrap gap-8" style={{ marginBottom: 8 }}>
            {m.attachments.map((a: any, i: number) => (
              <span key={i} className="badge"><FileText size={12} aria-hidden="true" /> {a.name}</span>
            ))}
          </div>
        )}
        {m.tool_events && m.tool_events.filter((e) => e.phase === "start").length > 0 && (
          <div className="row wrap gap-8" style={{ marginBottom: 8 }}>
            {m.tool_events
              .filter((e) => e.phase === "start")
              .map((e, i) => (
                <span key={i} className="badge">
                  <Wrench size={11} aria-hidden="true" /> {e.tool}
                  <span className="faint">{JSON.stringify(e.args ?? {}).slice(0, 40)}</span>
                </span>
              ))}
          </div>
        )}
        {editing ? (
          <div className="msg-edit">
            <textarea
              ref={editRef}
              className="msg-edit-input"
              value={draft}
              onChange={(e) => setDraft(e.target.value)}
              onKeyDown={(e) => {
                if (e.key === "Enter" && !e.shiftKey) {
                  e.preventDefault();
                  onSaveEdit(draft);
                }
                if (e.key === "Escape") {
                  e.preventDefault();
                  onCancelEdit();
                }
              }}
              aria-label="Edit message"
              rows={1}
            />
            <div className="row gap-8">
              <button type="button" className="btn btn-primary btn-sm" onClick={() => onSaveEdit(draft)} disabled={!draft.trim()}>
                Save &amp; send
              </button>
              <button type="button" className="btn btn-sm" onClick={onCancelEdit}>Cancel</button>
            </div>
          </div>
        ) : (
          <div className="msg-content">
            {m.role === "user" ? (
              <div style={{ whiteSpace: "pre-wrap" }}>{m.content}</div>
            ) : m.content ? (
              <ReactMarkdown remarkPlugins={[remarkGfm]}>{m.content}</ReactMarkdown>
            ) : m.streaming ? (
              <div className="row gap-8 muted"><span className="spinner" /> thinking…</div>
            ) : null}
            {m.streaming && m.content && <span className="pulse">▍</span>}
          </div>
        )}
      </div>
    </div>
  );
}
