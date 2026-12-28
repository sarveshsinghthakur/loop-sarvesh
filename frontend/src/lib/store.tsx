"use client";

/**
 * Shared app state: split into narrow contexts internally (toasts, live events,
 * and core app state) while keeping `useApp()` backwards-compatible.
 * All data comes from the real API.
 */
import React, { createContext, useCallback, useContext, useEffect, useMemo, useRef, useState } from "react";
import { api, apiCached, getToken, openEvents } from "./api";

export type Toast = { id: number; text: string; kind: "ok" | "error" | "info" };
export type ActivityItem = { ts: number; type: string; label: string; detail?: any };
export type ToolActivity = { name: string; ts: number; done: boolean };

type ToastCtxValue = {
  toasts: Toast[];
  toast: (text: string, kind?: Toast["kind"]) => void;
  dismissToast: (id: number) => void;
};

type ToastActionValue = {
  toast: (text: string, kind?: Toast["kind"]) => void;
  dismissToast: (id: number) => void;
};

type LiveCtxValue = {
  events: ActivityItem[];
  toolActivity: ToolActivity[];
  noteTool: (name: string, phase?: string) => void;
  tasks: any[];
  refreshTasks: () => Promise<void>;
  connected: boolean;
};

type CoreCtxValue = {
  ready: boolean;
  bootError: string | null;
  providers: any[];
  refreshProviders: () => Promise<void>;
  agents: any[];
  tools: any[];
  agent: string;
  setAgent: (a: string) => void;
  providerId: string | null;
  setProviderId: (p: string | null) => void;
  model: string;
  setModel: (m: string) => void;
  applySelection: (sel: any) => void;
  persistSelection: (providerId: string | null, model: string) => Promise<void>;
  conversationId: string | null;
  setConversationId: (id: string | null) => void;
  conversationTitle: string;
  setConversationTitle: (t: string) => void;
  theme: "dark" | "light";
  toggleTheme: () => void;
  localOnly: boolean;
  refreshFlags: () => Promise<void>;
};

type Ctx = CoreCtxValue & ToastCtxValue & LiveCtxValue;

const ToastCtx = createContext<ToastCtxValue | null>(null);
const ToastActionCtx = createContext<ToastActionValue | null>(null);
const LiveCtx = createContext<LiveCtxValue | null>(null);
const CoreCtx = createContext<CoreCtxValue | null>(null);

/** Stable toast action hook — never causes re-renders when toasts appear/dismiss. */
export function useToast(): ToastActionValue {
  const v = useContext(ToastActionCtx);
  if (!v) throw new Error("useToast outside provider");
  return v;
}

/** Subscribes to active toast list (for the toast viewport). */
export function useToasts(): ToastCtxValue {
  const v = useContext(ToastCtx);
  if (!v) throw new Error("useToasts outside provider");
  return v;
}

/** Subscribes to live WS events, tool activity, and task polling state. */
export function useLiveEvents(): LiveCtxValue {
  const v = useContext(LiveCtx);
  if (!v) throw new Error("useLiveEvents outside provider");
  return v;
}

/** Subscribes to core app configuration (agents, providers, selection, theme, mode). */
export function useCoreApp(): CoreCtxValue {
  const v = useContext(CoreCtx);
  if (!v) throw new Error("useCoreApp outside provider");
  return v;
}

/** Combined backwards-compatible hook. Prefer narrow hooks in hot components. */
export function useApp(): Ctx {
  const core = useCoreApp();
  const toasts = useToasts();
  const live = useLiveEvents();
  return useMemo(() => ({ ...core, ...toasts, ...live }), [core, toasts, live]);
}

export function AppProvider({ children }: { children: React.ReactNode }) {
  const [ready, setReady] = useState(false);
  const [bootError, setBootError] = useState<string | null>(null);
  const [providers, setProviders] = useState<any[]>([]);
  const [agents, setAgents] = useState<any[]>([]);
  const [tools, setTools] = useState<any[]>([]);
  const [agent, setAgent] = useState("assistant");
  const [providerId, setProviderId] = useState<string | null>(null);
  const [model, setModel] = useState("");
  const [conversationId, setConversationId] = useState<string | null>(null);
  const [conversationTitle, setConversationTitle] = useState("");
  const [toasts, setToasts] = useState<Toast[]>([]);
  const [events, setEvents] = useState<ActivityItem[]>([]);
  const [toolActivity, setToolActivity] = useState<ToolActivity[]>([]);
  const [tasks, setTasks] = useState<any[]>([]);
  const [theme, setTheme] = useState<"dark" | "light">("light");
  const [connected, setConnected] = useState(false);
  const [localOnly, setLocalOnly] = useState(false);

  const toastSeq = useRef(0);
  const toastTimers = useRef<Map<number, ReturnType<typeof setTimeout>>>(new Map());
  const themeInitialized = useRef(false);
  const appliedCssKeys = useRef<string[]>([]);

  useEffect(() => {
    const timers = toastTimers.current;
    return () => {
      for (const timer of timers.values()) clearTimeout(timer);
      timers.clear();
    };
  }, []);

  const dismissToast = useCallback((id: number) => {
    const existing = toastTimers.current.get(id);
    if (existing) {
      clearTimeout(existing);
      toastTimers.current.delete(id);
    }
    setToasts((t) => t.filter((x) => x.id !== id));
  }, []);

  const toast = useCallback((text: string, kind: Toast["kind"] = "info") => {
    const id = ++toastSeq.current;
    setToasts((t) => {
      const next = [...t.slice(-3), { id, text, kind }];
      // Clean up timer for any evicted toast
      const evicted = t.slice(0, Math.max(0, t.length - 3));
      for (const e of evicted) {
        const tm = toastTimers.current.get(e.id);
        if (tm) {
          clearTimeout(tm);
          toastTimers.current.delete(e.id);
        }
      }
      return next;
    });
    const timer = setTimeout(() => {
      toastTimers.current.delete(id);
      setToasts((t) => t.filter((x) => x.id !== id));
    }, 4200);
    toastTimers.current.set(id, timer);
  }, []);

  const noteTool = useCallback((name: string, phase: string = "start") => {
    if (!name) return;
    setToolActivity((prev) => {
      if (phase === "end" || phase === "done" || phase === "error") {
        let updated = false;
        return prev.map((t) => {
          if (!updated && !t.done && t.name === name) {
            updated = true;
            return { ...t, done: true };
          }
          return t;
        });
      }
      return [{ name, ts: Date.now(), done: false }, ...prev].slice(0, 8);
    });
  }, []);

  const refreshProviders = useCallback(async () => {
    try {
      const list = await api<any[]>("/api/providers");
      setProviders(list);
      setProviderId((cur) => {
        if (cur && list.some((p) => p.id === cur)) return cur;
        return list.find((p) => p.enabled)?.id ?? null;
      });
    } catch (e: any) {
      if (e?.status === 403 || e?.status === 401) {
        setBootError("Authentication failed — is the LOOP backend running on 127.0.0.1:8765?");
      }
    }
  }, []);

  const refreshFlags = useCallback(async () => {
    try {
      const s = await apiCached<any>("/api/settings", 5000);
      setLocalOnly(Boolean(s?.local_only));
    } catch {}
  }, []);

  const refreshTasks = useCallback(async () => {
    try {
      setTasks(await api<any[]>("/api/tasks?limit=30"));
    } catch {}
  }, []);

  // Apply the backend-persisted active provider/model (shared with the CLI and
  // slash commands). Called after slash commands and on boot.
  const applySelection = useCallback((sel: any) => {
    if (!sel) return;
    if (sel.provider_id) setProviderId(sel.provider_id);
    if (typeof sel.model === "string") setModel(sel.model);
  }, []);

  const persistSelection = useCallback(
    async (pid: string | null, m: string) => {
      try {
        const sel = await api<any>("/api/commands/state", {
          method: "POST",
          json: { provider_id: pid ?? "", model: m },
        });
        applySelection(sel);
      } catch {
        // Selection persistence is best-effort; local state still drives chat.
      }
    },
    [applySelection],
  );

  useEffect(() => {
    let alive = true;
    (async () => {
      try {
        await getToken();
        const [ag, tl, sel, provList, settingsRes] = await Promise.all([
          apiCached<any[]>("/api/agents", 10000),
          apiCached<any[]>("/api/agents/tools", 10000),
          api<any>("/api/commands/state").catch(() => null),
          api<any[]>("/api/providers").catch(() => [] as any[]),
          apiCached<any>("/api/settings", 5000).catch(() => null),
        ]);
        if (!alive) return;
        setProviders(provList);
        if (sel?.provider_id && provList.some((p) => p.id === sel.provider_id)) {
          setProviderId(sel.provider_id);
        } else {
          setProviderId(provList.find((p) => p.enabled)?.id ?? null);
        }
        if (sel && typeof sel.model === "string") {
          setModel(sel.model);
        }
        setAgents(ag);
        setTools(tl);
        if (settingsRes) setLocalOnly(Boolean(settingsRes.local_only));
        setReady(true);
        void refreshTasks();
      } catch (e: any) {
        if (alive) {
          setBootError(
            e instanceof TypeError
              ? "Cannot reach the LOOP local service. Start it with `loop serve` (http://127.0.0.1:8765)."
              : e?.message ?? "Failed to initialize",
          );
        }
      }
    })();
    return () => {
      alive = false;
    };
  }, [refreshTasks]);

  // Listen for settings changes (e.g. toggling local_only) from anywhere
  useEffect(() => {
    const onSettings = () => void refreshFlags();
    window.addEventListener("loop:settings-changed", onSettings);
    return () => window.removeEventListener("loop:settings-changed", onSettings);
  }, [refreshFlags]);

  // Live event stream (scan progress, task updates, connector events) with auto-reconnect.
  useEffect(() => {
    if (!ready) return;
    let closer: { close: () => void } | null = null;
    let cancelled = false;
    (async () => {
      try {
        const c = await openEvents(
          (evt) => {
            if (evt.type === "ping") return;
            const rawTs = typeof evt.ts === "number" ? evt.ts : 0;
            const ts = rawTs > 1e12 ? rawTs : rawTs > 0 ? rawTs * 1000 : Date.now();
            const label = describeEvent(evt);
            if (label) {
              setEvents((prev) => [{ ts, type: evt.type, label, detail: evt.data }, ...prev].slice(0, 60));
            }
            if (evt.type?.startsWith("task.") || evt.type?.startsWith("scan.")) {
              void refreshTasks();
            }
            if (evt.type === "schedule.notification") {
              const ok = Boolean(evt.data?.ok);
              toast(
                ok
                  ? `Scheduled task finished: ${String(evt.data?.output ?? "").slice(0, 120)}`
                  : `Scheduled task failed: ${String(evt.data?.error ?? "").slice(0, 120)}`,
                ok ? "ok" : "error",
              );
            }
          },
          (isConnected) => {
            if (!cancelled) setConnected(isConnected);
          },
        );
        if (cancelled) c.close();
        else closer = c;
      } catch {
        if (!cancelled) setConnected(false);
      }
    })();
    return () => {
      cancelled = true;
      closer?.close();
    };
  }, [ready, refreshTasks, toast]);

  // Theme initialization
  useEffect(() => {
    const stored = typeof window !== "undefined" ? window.localStorage.getItem("loop-theme") : null;
    if (stored === "light" || stored === "dark") {
      setTheme(stored);
      document.documentElement.classList.toggle("light", stored === "light");
    }
    themeInitialized.current = true;
  }, []);

  // Shared theme engine: the backend holds the active theme (presets or custom)
  // and the GUI applies its tokens as CSS variables. Clear previous overrides
  // first so switching back from a custom theme never leaves stale colors.
  const applyBackendTheme = useCallback(async () => {
    try {
      const active = await api<any>("/api/themes/active");
      const root = document.documentElement;
      for (const oldKey of appliedCssKeys.current) {
        root.style.removeProperty(oldKey);
      }
      const nextKeys: string[] = [];
      for (const [key, value] of Object.entries(active.css ?? {})) {
        if (value !== null && value !== undefined && value !== "") {
          root.style.setProperty(key, String(value));
          nextKeys.push(key);
        }
      }
      appliedCssKeys.current = nextKeys;
      const isLight = isThemeLight(active.id, active.tokens?.bg);
      root.classList.toggle("light", isLight);
      setTheme(isLight ? "light" : "dark");
    } catch {
      // Theme is cosmetic; a failure must not block the app.
    }
  }, []);

  useEffect(() => {
    if (!ready) return;
    void applyBackendTheme();
    const onChange = () => void applyBackendTheme();
    window.addEventListener("loop:theme-changed", onChange);
    return () => window.removeEventListener("loop:theme-changed", onChange);
  }, [ready, applyBackendTheme]);

  useEffect(() => {
    if (!themeInitialized.current) return;
    document.documentElement.classList.toggle("light", theme === "light");
    try {
      window.localStorage.setItem("loop-theme", theme);
    } catch {}
  }, [theme]);

  const themeRef = useRef(theme);
  useEffect(() => {
    themeRef.current = theme;
  }, [theme]);

  const toggleTheme = useCallback(() => {
    const next: "dark" | "light" = themeRef.current === "dark" ? "light" : "dark";
    setTheme(next);
    api(`/api/themes/${next}/activate`, { method: "POST" })
      .then(() => window.dispatchEvent(new Event("loop:theme-changed")))
      .catch(() => {
        // Keep local toggle even if backend theme activation isn't available
      });
  }, []);

  const toastActions = useMemo<ToastActionValue>(() => ({ toast, dismissToast }), [toast, dismissToast]);
  const toastValue = useMemo<ToastCtxValue>(() => ({ toasts, toast, dismissToast }), [toasts, toast, dismissToast]);
  const liveValue = useMemo<LiveCtxValue>(
    () => ({ events, toolActivity, noteTool, tasks, refreshTasks, connected }),
    [events, toolActivity, noteTool, tasks, refreshTasks, connected],
  );
  const coreValue = useMemo<CoreCtxValue>(
    () => ({
      ready,
      bootError,
      providers,
      refreshProviders,
      agents,
      tools,
      agent,
      setAgent,
      providerId,
      setProviderId,
      model,
      setModel,
      applySelection,
      persistSelection,
      conversationId,
      setConversationId,
      conversationTitle,
      setConversationTitle,
      theme,
      toggleTheme,
      localOnly,
      refreshFlags,
    }),
    [
      ready,
      bootError,
      providers,
      refreshProviders,
      agents,
      tools,
      agent,
      providerId,
      model,
      applySelection,
      persistSelection,
      conversationId,
      conversationTitle,
      theme,
      toggleTheme,
      localOnly,
      refreshFlags,
    ],
  );

  return (
    <CoreCtx.Provider value={coreValue}>
      <LiveCtx.Provider value={liveValue}>
        <ToastActionCtx.Provider value={toastActions}>
          <ToastCtx.Provider value={toastValue}>{children}</ToastCtx.Provider>
        </ToastActionCtx.Provider>
      </LiveCtx.Provider>
    </CoreCtx.Provider>
  );
}

function isThemeLight(id?: string, bgHex?: string): boolean {
  if (id === "light" || id === "minimal" || id === "paper" || id === "solarized-light") return true;
  if (id === "dark" || id === "midnight" || id === "nord" || id === "dracula") return false;
  if (typeof bgHex === "string" && /^#[0-9a-fA-F]{6}$/.test(bgHex)) {
    const r = parseInt(bgHex.slice(1, 3), 16);
    const g = parseInt(bgHex.slice(3, 5), 16);
    const b = parseInt(bgHex.slice(5, 7), 16);
    return 0.299 * r + 0.587 * g + 0.114 * b > 155;
  }
  return false;
}

function describeEvent(evt: any): string | null {
  switch (evt.type) {
    case "scan.progress":
      return `Scanning ${evt.data?.current ?? "…"} (${evt.data?.scanned}/${evt.data?.total})`;
    case "scan.done":
      return `Scan finished — ${evt.data?.stats?.findings ?? 0} findings in ${evt.data?.stats?.scanned ?? 0} files`;
    case "task.started":
      return `Task started: ${evt.data?.name ?? evt.data?.kind}`;
    case "task.done":
      return `Task done: ${evt.data?.task_id?.slice(0, 8)}`;
    case "task.error":
      return `Task failed: ${String(evt.data?.error ?? "").slice(0, 80)}`;
    case "connector.event":
      return `Connector ${evt.data?.connector_id}: ${evt.data?.action}`;
    case "scheduler.ran":
      return `Scheduled job ${evt.data?.name}: ${evt.data?.ok ? "ok" : evt.data?.error}`;
    case "schedule.created":
      return `Scheduled: ${evt.data?.name} (${evt.data?.when})`;
    case "schedule.started":
      return `Scheduled task running (${evt.data?.kind})`;
    case "schedule.notification":
      return evt.data?.ok
        ? "Scheduled task finished"
        : `Scheduled task failed: ${String(evt.data?.error ?? "").slice(0, 80)}`;
    default:
      return null;
  }
}
