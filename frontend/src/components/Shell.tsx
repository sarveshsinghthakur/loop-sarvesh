"use client";

import React, { useCallback, useEffect, useState } from "react";
import Link from "next/link";
import { usePathname, useRouter } from "next/navigation";
import {
  MessageSquarePlus, History, Bot, ShieldCheck, FolderOpen, Plug, Cpu,
  Mail, MonitorSmartphone, Clock, ListChecks, Settings, Sun, Moon,
  X, WifiOff, PanelRight, Menu, Shield, Sparkles, Activity, Wrench,
  Timer, Zap, MessageSquare, Gauge, CalendarClock, Mic, Code2, Image as ImageIcon, Shapes,
  Workflow, Palette, BotMessageSquare, Search, Layers,
} from "lucide-react";
import { api } from "@/lib/api";
import { useApp } from "@/lib/store";
import { LoopLogo } from "@/components/LoopLogo";
import { CommandPalette } from "@/components/CommandPalette";

const NAV = [
  { group: "Workspace" },
  { href: "/", label: "New Chat", icon: MessageSquarePlus, action: "new-chat", hue: 265 },
  { href: "/history", label: "Chat History", icon: History, hue: 220 },
  { href: "/agents", label: "AI Agents", icon: Bot, hue: 280 },
  { group: "Security" },
  { href: "/security", label: "Security Scanner", icon: ShieldCheck, hue: 150 },
  { href: "/files", label: "File Manager", icon: FolderOpen, hue: 38 },
  { group: "Integrations" },
  { href: "/connectors", label: "Connectors", icon: Plug, hue: 208 },
  { href: "/models", label: "AI Models", icon: Cpu, hue: 268 },
  { group: "Agents" },
  { href: "/agent-manager", label: "Agent Manager", icon: BotMessageSquare, hue: 300 },
  { href: "/skills", label: "Skills", icon: Layers, hue: 55 },
  { href: "/email", label: "Email Agent", icon: Mail, hue: 8 },
  { href: "/computer", label: "Computer Agent", icon: MonitorSmartphone, hue: 190 },
  { href: "/operator", label: "Operator", icon: Sparkles, hue: 46 },
  { href: "/scheduler", label: "Scheduler", icon: CalendarClock, hue: 320 },
  { href: "/voice", label: "Talk to LOOP", icon: Mic, hue: 252 },
  { href: "/coding", label: "Coding Workspace", icon: Code2, hue: 140 },
  { href: "/images", label: "Images", icon: ImageIcon, hue: 335 },
  { href: "/icons", label: "Icons", icon: Shapes, hue: 60 },
  { href: "/workflows", label: "Workflows", icon: Workflow, hue: 175 },
  { href: "/automation", label: "Automation", icon: Clock, hue: 230 },
  { href: "/tasks", label: "Task History", icon: ListChecks, hue: 100 },
  { group: "System" },
  { href: "/theme", label: "Themes", icon: Palette, hue: 290 },
  { href: "/settings", label: "Settings", icon: Settings, hue: 212 },
] as const;

function focusComposer() {
  window.dispatchEvent(new CustomEvent("loop:focus-composer"));
}

// The GUI needs the LOOP server on the same machine. On a hosted page (Vercel,
// Netlify) there is no server, so show install steps instead of an error.
function isHostedPage(): boolean {
  if (typeof window === "undefined") return false;
  const host = window.location.hostname;
  return !["localhost", "127.0.0.1", "::1", "[::1]"].includes(host);
}

function HostedLanding() {
  const local = `http://127.0.0.1:8765`;
  return (
    <div className="center" style={{ minHeight: "100dvh", padding: 24, background: "var(--canvas)" }}>
      <div className="card" style={{ maxWidth: 620, width: "100%", borderRadius: 28, padding: 28 }}>
        <div className="row gap-12" style={{ marginBottom: 16 }}>
          <LoopLogo size={44} />
          <div>
            <div className="topbar-title">LOOP runs on your computer</div>
            <div className="small muted" style={{ marginTop: 2 }}>Local-first AI agent platform</div>
          </div>
        </div>

        <p className="muted" style={{ lineHeight: 1.65, fontSize: 13.5, marginBottom: 14 }}>
          This page is only the interface. Chat, scanning and connectors need the LOOP
          server on your own machine, so your keys and files never leave your computer.
        </p>

        <div className="tiny faint" style={{ marginBottom: 6, letterSpacing: 0.4 }}>1. INSTALL</div>
        <pre className="code">{`pip install loop-sarvesh`}</pre>

        <div className="tiny faint" style={{ margin: "14px 0 6px", letterSpacing: 0.4 }}>2. START THE APP</div>
        <pre className="code">{`loop --gui`}</pre>

        <div className="tiny faint" style={{ margin: "14px 0 6px", letterSpacing: 0.4 }}>3. OPEN IT</div>
        <p className="muted small" style={{ lineHeight: 1.6, marginBottom: 14 }}>
          The browser opens <span className="mono">{local}</span> by itself. You can also open it now,
          after the server starts.
        </p>

        <div className="row wrap gap-8">
          <a className="btn btn-primary" href={local}>Open my local LOOP</a>
          <a className="btn" href="https://pypi.org/project/loop-sarvesh/" target="_blank" rel="noreferrer">PyPI</a>
          <a className="btn" href="https://github.com/sarveshsinghthakur/loop-sarvesh" target="_blank" rel="noreferrer">GitHub</a>
          <a className="btn" href="https://loop-agentic-ai.vercel.app" target="_blank" rel="noreferrer">Website</a>
        </div>

        <div className="tiny faint" style={{ marginTop: 16, lineHeight: 1.6 }}>
          A fresh install has no AI provider, no connector and no API key. Add your own
          in Settings, and they stay in your local vault.
        </div>
      </div>
    </div>
  );
}

// Pages offered by the command center, taken from the navigation list.
export const PAGES = NAV.filter((item) => "href" in item).map((item) => ({
  href: (item as { href: string }).href,
  label: (item as { label: string }).label,
}));

export function Shell({ children }: { children: React.ReactNode }) {
  const app = useApp();
  const pathname = usePathname();
  const router = useRouter();
  const [panelOpen, setPanelOpen] = useState(true);
  const [navOpen, setNavOpen] = useState(false);
  const [paletteOpen, setPaletteOpen] = useState(false);
  const [recentChats, setRecentChats] = useState<any[]>([]);
  const [hostedPage, setHostedPage] = useState(false);

  // Set after mount so the server HTML and the first client render match.
  useEffect(() => {
    setHostedPage(isHostedPage());
  }, []);

  // Inspector is visible on desktop and collapsed by default on narrow screens.
  useEffect(() => {
    const mq = window.matchMedia("(min-width: 1024px)");
    const sync = () => setPanelOpen(mq.matches);
    sync();
    mq.addEventListener("change", sync);
    return () => mq.removeEventListener("change", sync);
  }, []);

  // Close the mobile navigation drawer after a route change.
  useEffect(() => {
    setNavOpen(false);
  }, [pathname]);

  // Recent chats for the left rail.
  useEffect(() => {
    let alive = true;
    const load = async () => {
      try {
        const list = await api<any[]>("/api/chat/conversations");
        if (alive) setRecentChats((list ?? []).slice(0, 5));
      } catch {}
    };
    load();
    const onChanged = () => load();
    window.addEventListener("loop:conversations-changed", onChanged);
    return () => {
      alive = false;
      window.removeEventListener("loop:conversations-changed", onChanged);
    };
  }, [app.conversationId, pathname]);

  // Ctrl+K / Cmd+K opens the command center from anywhere.
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "k") {
        e.preventDefault();
        setPaletteOpen(true);
      }
      if (e.key === "Escape") setNavOpen(false);
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, []);

  // Another component can ask for the composer (for example a palette action).
  useEffect(() => {
    const onFocus = () => {
      if (pathname !== "/") {
        router.push("/");
        window.setTimeout(focusComposer, 180);
      } else {
        focusComposer();
      }
    };
    window.addEventListener("loop:open-composer", onFocus);
    return () => window.removeEventListener("loop:open-composer", onFocus);
  }, [router, pathname]);

  const startNewChat = useCallback(() => {
    app.setConversationId(null);
    app.setConversationTitle("");
    setNavOpen(false);
    if (pathname !== "/") router.push("/");
    window.setTimeout(
      () => window.dispatchEvent(new CustomEvent("loop:new-chat")),
      pathname === "/" ? 30 : 180,
    );
  }, [app, pathname, router]);

  const openChat = useCallback((c: any) => {
    app.setConversationId(c.id);
    app.setConversationTitle(c.title || "");
    app.setAgent(c.agent || "assistant");
    setNavOpen(false);
    if (pathname !== "/") router.push("/");
  }, [app, pathname, router]);

  if (hostedPage) {
    return <HostedLanding />;
  }

  if (app.bootError) {
    return (
      <div className="center" style={{ minHeight: "100dvh", padding: 24, background: "var(--canvas)" }}>
        <div className="card" style={{ maxWidth: 520, width: "100%", borderRadius: 28, padding: 24 }}>
          <div className="row gap-12" style={{ marginBottom: 14 }}>
            <div className="empty-icon" style={{ margin: 0, width: 44, height: 44 }}>
              <WifiOff size={18} className="motion-icon" />
            </div>
            <div>
              <div className="topbar-title">LOOP service is not reachable</div>
              <div className="mono muted" style={{ marginTop: 2, fontSize: 11 }}>Local API · 127.0.0.1:8765</div>
            </div>
          </div>
          <p className="muted" style={{ lineHeight: 1.65, fontSize: 13.5 }}>{app.bootError}</p>
          <pre className="code">{`cd backend-project-root\nloop serve\n# or\npython -m uvicorn backend.api.app:app --host 127.0.0.1 --port 8765`}</pre>
        </div>
      </div>
    );
  }

  return (
    <div className={`app-shell${panelOpen ? "" : " panel-closed"}`}>
      {navOpen && (
        <button
          type="button"
          className="sidebar-backdrop"
          aria-label="Close navigation"
          onClick={() => setNavOpen(false)}
        />
      )}

      <aside id="app-navigation" className={`sidebar${navOpen ? " open" : ""}`} aria-label="Primary navigation">
        <div className="brand">
          <div className="brand-mark" aria-hidden="true">
            <LoopLogo size={42} />
          </div>
          <div className="brand-copy">
            <div className="brand-name">LOOP</div>
            <div className="brand-sub">AI AGENT PLATFORM</div>
          </div>
          <button
            type="button"
            className="icon-btn sidebar-close"
            aria-label="Close navigation"
            onClick={() => setNavOpen(false)}
          >
            <X size={18} />
          </button>
        </div>

        <button type="button" className="new-chat-btn" onClick={startNewChat}>
          <MessageSquarePlus size={18} strokeWidth={2} aria-hidden="true" />
          <span>New Chat</span>
        </button>

        <nav className="nav-groups" aria-label="Sections">
          {NAV.map((item, i) => {
            if ("group" in item) {
              return (
                <div key={i} className="nav-section-label">
                  {item.group}
                </div>
              );
            }
            const Icon = item.icon;
            const isNewChat = "action" in item && item.action === "new-chat";
            const active = item.href === "/" ? pathname === "/" : pathname.startsWith(item.href);
            return (
              <Link
                key={item.href}
                href={item.href}
                className={`nav-item${active ? " active" : ""}`}
                aria-current={active ? "page" : undefined}
                onClick={(e) => {
                  if (isNewChat) {
                    e.preventDefault();
                    startNewChat();
                  } else {
                    setNavOpen(false);
                  }
                }}
              >
                <span className="nav-ico" style={{ "--hue": item.hue } as React.CSSProperties} aria-hidden="true">
                  <Icon size={16} strokeWidth={2} />
                </span>
                <span>{item.label}</span>
              </Link>
            );
          })}
        </nav>

        {recentChats.length > 0 && (
          <>
            <div className="nav-section-label">Recent chats</div>
            <div className="recent-chats" aria-label="Recent chats">
              {recentChats.map((c) => (
                <button
                  type="button"
                  key={c.id}
                  className={`recent-chat${app.conversationId === c.id ? " active" : ""}`}
                  onClick={() => openChat(c)}
                  title={c.title || "Untitled"}
                >
                  <MessageSquare size={14} className="motion-icon" aria-hidden="true" />
                  <span className="recent-chat-title">{c.title || "Untitled"}</span>
                </button>
              ))}
            </div>
          </>
        )}

        <div className="sidebar-foot">
          <span className="sidebar-status">
            <span className={`pill-dot ${app.connected ? "dot-ok" : "dot-idle"}`} aria-hidden="true" />
            {app.connected ? "live" : "offline"}
          </span>
          <span className="sidebar-actions">
            <button
              type="button"
              className="icon-btn"
              onClick={() => setPaletteOpen(true)}
              aria-label="Open command center"
              title="Command center (Ctrl+K)"
            >
              <Search size={16} />
            </button>
            <button
              type="button"
              className="icon-btn"
              onClick={app.toggleTheme}
              aria-label={app.theme === "dark" ? "Switch to light theme" : "Switch to dark theme"}
              title={app.theme === "dark" ? "Light theme" : "Dark theme"}
            >
              {app.theme === "dark" ? <Sun size={16} /> : <Moon size={16} />}
            </button>
            <button
              type="button"
              className="icon-btn"
              onClick={() => setPanelOpen((v) => !v)}
              aria-label={panelOpen ? "Hide inspector" : "Show inspector"}
              aria-pressed={panelOpen}
              aria-controls="agent-inspector"
              title="Toggle inspector"
            >
              <PanelRight size={16} />
            </button>
          </span>
        </div>
      </aside>

      <main className="main-area">
        <div className="mobile-bar">
          <button
            type="button"
            className="icon-btn"
            aria-label="Open navigation"
            aria-expanded={navOpen}
            aria-controls="app-navigation"
            onClick={() => setNavOpen(true)}
          >
            <Menu size={18} />
          </button>
          <div className="mobile-brand">
            <span className="brand-mark" aria-hidden="true">
              <LoopLogo size={30} />
            </span>
            <span>LOOP</span>
          </div>
          <button
            type="button"
            className="icon-btn"
            aria-label={panelOpen ? "Hide inspector" : "Show inspector"}
            aria-expanded={panelOpen}
            aria-controls="agent-inspector"
            onClick={() => setPanelOpen((v) => !v)}
          >
            <PanelRight size={18} />
          </button>
        </div>
        {children}
      </main>

      {panelOpen && <ContextPanel onNewChat={startNewChat} />}

      <CommandPalette open={paletteOpen} onClose={() => setPaletteOpen(false)} pages={PAGES} />

      <div
        aria-live="polite"
        style={{ position: "fixed", bottom: 18, right: 18, zIndex: 100, display: "flex", flexDirection: "column", gap: 8 }}
      >
        {app.toasts.map((t) => (
          <div key={t.id} className={`toast ${t.kind === "error" ? "toast-error" : t.kind === "ok" ? "toast-ok" : ""}`}>
            <div className="row-between" style={{ gap: 14 }}>
              <span>{t.text}</span>
              <button
                type="button"
                className="icon-btn icon-btn-sm"
                aria-label="Dismiss notification"
                onClick={() => app.dismissToast(t.id)}
              >
                <X size={14} />
              </button>
            </div>
          </div>
        ))}
      </div>
    </div>
  );
}

function ContextPanel({ onNewChat }: { onNewChat: () => void }) {
  const app = useApp();
  const [dash, setDash] = useState<any>(null);
  const [accounts, setAccounts] = useState<any[]>([]);
  const [sys, setSys] = useState<any>(null);
  const agent = app.agents.find((a) => a.id === app.agent);
  const provider = app.providers.find((p) => p.id === app.providerId);

  useEffect(() => {
    let t: ReturnType<typeof setTimeout>;
    let alive = true;
    const load = async () => {
      try {
        const [d, a] = await Promise.all([
          api("/api/security/dashboard"),
          api("/api/connectors/accounts"),
        ]);
        if (!alive) return;
        setDash(d);
        setAccounts(a);
      } catch {}
      if (alive) t = setTimeout(load, 8000);
    };
    load();
    return () => {
      alive = false;
      clearTimeout(t);
    };
  }, [app.tasks]);

  useEffect(() => {
    let t: ReturnType<typeof setTimeout>;
    let alive = true;
    const load = async () => {
      try {
        const d = await api("/api/system");
        if (alive) setSys(d);
      } catch {}
      if (alive) t = setTimeout(load, 5000);
    };
    load();
    return () => {
      alive = false;
      clearTimeout(t);
    };
  }, []);

  const activeTask = app.tasks.find((t) => t.status === "running" || t.status === "queued");
  const activeTools = app.toolActivity.length > 0
    ? app.toolActivity.slice(0, 4).map((t) => ({ name: t.name, status: t.done ? "done" : "running" }))
    : (app.tools ?? []).slice(0, 4).map((t: any) => ({ name: t.name ?? String(t), status: "ready" }));

  return (
    <aside id="agent-inspector" className="ctx-panel" aria-label="Agent and security inspector">
      <section className="ctx-section">
        <h2 className="ctx-title"><Sparkles size={13} aria-hidden="true" /> Agent status</h2>
        <div className="ctx-card ctx-card-agent">
          <div className="ctx-agent-icon" aria-hidden="true">
            <Shield size={20} strokeWidth={1.8} className="motion-icon" />
          </div>
          <div className="grow">
            <div className="ctx-agent-title">{agent?.name ?? "Assistant"}</div>
            <div className="ctx-agent-desc">{agent?.description ?? "General-purpose assistant."}</div>
            <div className="row gap-8" style={{ marginTop: 5 }}>
              <span className={`live-dot${app.connected ? "" : " off"}`} aria-hidden="true" />
              <span className="tiny muted">
                {activeTask ? "working" : app.connected ? "online · ready" : "offline"}
              </span>
            </div>
          </div>
        </div>
      </section>

      <section className="ctx-section">
        <h2 className="ctx-title"><Zap size={13} aria-hidden="true" /> Current task</h2>
        {activeTask ? (
          <div className="ctx-card" style={{ padding: 12 }}>
            <div className="strong small">{activeTask.name}</div>
            <div className="faint tiny" style={{ margin: "3px 0 7px" }}>
              {activeTask.status} · {Math.round((activeTask.progress ?? 0) * 100)}%
            </div>
            <div className="progress">
              <div className="progress-bar" style={{ width: `${Math.max(4, (activeTask.progress ?? 0) * 100)}%` }} />
            </div>
          </div>
        ) : (
          <p className="ctx-empty">No active task</p>
        )}
      </section>

      <section className="ctx-section">
        <h2 className="ctx-title"><Wrench size={13} aria-hidden="true" /> Active tools</h2>
        {activeTools.length === 0 ? (
          <p className="ctx-empty">No tools registered yet.</p>
        ) : (
          <div className="tool-list">
            {activeTools.map((t, i) => (
              <div key={`${t.name}-${i}`} className="tool-item" style={{ animationDelay: `${i * 40}ms` }}>
                <span className="tool-item-icon" aria-hidden="true">
                  <Wrench size={13} className="motion-icon" />
                </span>
                <span className="tool-item-name">{t.name.replace(/_/g, " ")}</span>
                <span className="tool-item-status">{t.status}</span>
              </div>
            ))}
          </div>
        )}
      </section>

      <section className="ctx-section">
        <h2 className="ctx-title"><Gauge size={13} aria-hidden="true" /> System info</h2>
        <div className="sys-list">
          <div className="sys-row">
            <div className="sys-row-head">
              <span className="row gap-4"><Cpu size={12} aria-hidden="true" /> CPU</span>
              <b>{sys ? `${sys.cpu}%` : "—"}</b>
            </div>
            <div className="meter">
              <div className="meter-bar" style={{ width: `${Math.max(2, Math.min(100, sys?.cpu ?? 0))}%` }} />
            </div>
          </div>
          <div className="sys-row">
            <div className="sys-row-head">
              <span className="row gap-4"><Activity size={12} aria-hidden="true" /> Memory</span>
              <b>{sys ? `${sys.memory}%` : "—"}</b>
            </div>
            <div className="meter">
              <div className="meter-bar" style={{ width: `${Math.max(2, Math.min(100, sys?.memory ?? 0))}%` }} />
            </div>
          </div>
          <div className="ctx-row" style={{ padding: "4px 0 0" }}>
            <span className="row gap-4"><Timer size={12} aria-hidden="true" /> Uptime</span>
            <b className="mono-value">{sys?.uptime ?? "—"}</b>
          </div>
          <div className="ctx-row" style={{ padding: "0 0 4px" }}>
            <span className="row gap-4"><MonitorSmartphone size={12} aria-hidden="true" /> Platform</span>
            <b className="mono-value">{sys?.platform ?? "—"}</b>
          </div>
        </div>
      </section>

      <section className="ctx-section">
        <h2 className="ctx-title"><Sparkles size={13} aria-hidden="true" /> Quick actions</h2>
        <div className="quick-grid">
          <button type="button" className="quick-action" onClick={onNewChat}>
            <span className="quick-icon" aria-hidden="true"><MessageSquarePlus size={14} className="motion-icon" /></span>
            <span>New chat</span>
          </button>
          <Link href="/security" className="quick-action">
            <span className="quick-icon" aria-hidden="true"><ShieldCheck size={14} className="motion-icon" /></span>
            <span>Run scan</span>
          </Link>
          <Link href="/models" className="quick-action">
            <span className="quick-icon" aria-hidden="true"><Cpu size={14} className="motion-icon" /></span>
            <span>AI models</span>
          </Link>
          <Link href="/connectors" className="quick-action">
            <span className="quick-icon" aria-hidden="true"><Plug size={14} className="motion-icon" /></span>
            <span>Connectors</span>
          </Link>
          <Link href="/agents" className="quick-action">
            <span className="quick-icon" aria-hidden="true"><Bot size={14} className="motion-icon" /></span>
            <span>Agents</span>
          </Link>
          <Link href="/settings" className="quick-action">
            <span className="quick-icon" aria-hidden="true"><Settings size={14} className="motion-icon" /></span>
            <span>Settings</span>
          </Link>
        </div>
      </section>

      <section className="ctx-section">
        <h2 className="ctx-title"><Cpu size={13} aria-hidden="true" /> Model</h2>
        <div className="ctx-card">
          <div className="ctx-row">
            <span>Selected</span>
            <b className="mono-value" title={app.model || "—"}>{app.model || "—"}</b>
          </div>
          <div className="ctx-row">
            <span>Provider</span>
            <b className="mono-value" title={provider?.name ?? "—"}>{provider?.name ?? "—"}</b>
          </div>
          <div className="ctx-row">
            <span>Type</span>
            <b>{provider ? (provider.is_local ? "Local" : "Cloud") : "—"}</b>
          </div>
        </div>
      </section>

      <section className="ctx-section">
        <h2 className="ctx-title"><Plug size={13} aria-hidden="true" /> Connected services</h2>
        {accounts.length === 0 ? (
          <p className="ctx-empty">No connectors connected.</p>
        ) : (
          <div className="ctx-card">
            {accounts.slice(0, 5).map((a) => (
              <div key={a.id} className="ctx-row">
                <span className="truncate">{a.connector_id}</span>
                <b className="row gap-4">
                  <span
                    className={`pill-dot ${a.status === "connected" ? "dot-ok" : a.status === "error" ? "dot-err" : "dot-warn"}`}
                    aria-hidden="true"
                  />
                  {a.status}
                </b>
              </div>
            ))}
          </div>
        )}
      </section>

      <section className="ctx-section">
        <h2 className="ctx-title"><Shield size={13} aria-hidden="true" /> Permission status</h2>
        <div className="ctx-card">
          <div className="ctx-row">
            <span>Autonomous mode</span>
            <b>{app.providerId !== null ? "configured" : "—"}</b>
          </div>
          <div className="ctx-row">
            <span>Approval gates</span>
            <span className="status-badge">active</span>
          </div>
        </div>
      </section>

      <section className="ctx-section">
        <h2 className="ctx-title"><Activity size={13} aria-hidden="true" /> Execution steps</h2>
        {app.events.length === 0 ? (
          <p className="ctx-empty">No activity yet. Run a scan or start a chat.</p>
        ) : (
          <div className="ctx-events">
            {app.events.slice(0, 14).map((e, i) => (
              <div key={i} className="ctx-event">
                <div className="truncate">{e.label}</div>
                <div className="ctx-event-time">{new Date(e.ts).toLocaleTimeString()}</div>
              </div>
            ))}
          </div>
        )}
      </section>

      <section className="ctx-section">
        <h2 className="ctx-title"><ShieldCheck size={13} aria-hidden="true" /> Security</h2>
        <div className="ctx-card">
          <div className="ctx-row">
            <span>Files scanned</span>
            <span className="count-badge">{dash?.total_files_scanned ?? 0}</span>
          </div>
          <div className="ctx-row">
            <span>Confirmed</span>
            <span className="count-badge">{dash?.confirmed_detections ?? 0}</span>
          </div>
          <div className="ctx-row">
            <span>Quarantined</span>
            <span className="count-badge">{dash?.files_quarantined ?? 0}</span>
          </div>
        </div>
      </section>
    </aside>
  );
}
