/**
 * LOOP API client.
 *
 * Auth: the backend is bound to 127.0.0.1 and requires a per-install token.
 * The browser obtains it from /api/bootstrap (loopback only) and keeps it in
 * memory. It is NEVER written to localStorage.
 *
 * In dev, Next rewrites /api/* and /ws to the backend (see next.config.ts).
 */

const BASE = process.env.NEXT_PUBLIC_LOOP_API ?? "";

let token: string | null = null;
let tokenPromise: Promise<string> | null = null;

// In-flight GET request deduplication & short-TTL response cache.
const inFlightGets = new Map<string, Promise<unknown>>();
const getCache = new Map<string, { data: unknown; expiresAt: number }>();
const DEFAULT_CACHE_TTL_MS = 2500;
const DEFAULT_TIMEOUT_MS = 30_000;

export function invalidateApiCache(prefix?: string): void {
  if (!prefix) {
    getCache.clear();
    return;
  }
  for (const key of getCache.keys()) {
    if (key.startsWith(prefix)) getCache.delete(key);
  }
}

export async function getToken(forceRefresh = false): Promise<string> {
  if (forceRefresh) {
    token = null;
    tokenPromise = null;
  }
  if (token) return token;
  if (!tokenPromise) {
    tokenPromise = fetch(`${BASE}/api/bootstrap`, { cache: "no-store" })
      .then((r) => {
        if (!r.ok) throw new ApiError(`Bootstrap failed (${r.status})`, r.status);
        return r.json();
      })
      .then((d) => {
        token = d.token as string;
        return token;
      })
      .catch((e) => {
        tokenPromise = null;
        throw e;
      });
  }
  return tokenPromise;
}

export class ApiError extends Error {
  status: number;
  code?: string;
  constructor(message: string, status: number, code?: string) {
    super(message);
    this.name = "ApiError";
    this.status = status;
    this.code = code;
  }
}

async function authHeaders(extra?: Record<string, string>, forceRefresh = false): Promise<Record<string, string>> {
  const t = await getToken(forceRefresh);
  return { "X-LOOP-Token": t, ...(extra ?? {}) };
}

type ApiOptions = RequestInit & {
  json?: unknown;
  /** Optional TTL in ms for caching GET responses. Pass 0 to bypass cache. */
  cacheTtl?: number;
  /** Deduplicate concurrent identical GET requests (default true). */
  dedupe?: boolean;
  /** Request timeout in ms (default 30s; pass 0 to disable). */
  timeoutMs?: number;
};

function mergeAbortSignals(caller?: AbortSignal | null, timeoutMs?: number): { signal?: AbortSignal; cleanup: () => void } {
  const ms = timeoutMs ?? DEFAULT_TIMEOUT_MS;
  if (!ms && !caller) return { signal: undefined, cleanup: () => {} };
  if (!ms && caller) return { signal: caller, cleanup: () => {} };

  const controller = new AbortController();
  const timer = setTimeout(() => {
    controller.abort(new DOMException("Request timed out", "TimeoutError"));
  }, ms);

  const onCallerAbort = () => controller.abort(caller?.reason);
  if (caller) {
    if (caller.aborted) {
      clearTimeout(timer);
      controller.abort(caller.reason);
      return { signal: controller.signal, cleanup: () => {} };
    }
    caller.addEventListener("abort", onCallerAbort, { once: true });
  }

  return {
    signal: controller.signal,
    cleanup: () => {
      clearTimeout(timer);
      caller?.removeEventListener("abort", onCallerAbort);
    },
  };
}

async function executeFetch<T>(path: string, init?: ApiOptions, retried = false): Promise<T> {
  const method = (init?.method ?? "GET").toUpperCase();
  const headers = await authHeaders(
    init?.json !== undefined ? { "Content-Type": "application/json" } : undefined,
    retried,
  );
  const { signal, cleanup } = mergeAbortSignals(init?.signal, init?.timeoutMs);
  let res: Response;
  try {
    res = await fetch(`${BASE}${path}`, {
      ...init,
      method,
      signal,
      headers: { ...headers, ...(init?.headers ?? {}) },
      body: init?.json !== undefined ? JSON.stringify(init.json) : init?.body,
    });
  } catch (err) {
    cleanup();
    if (err instanceof DOMException && err.name === "TimeoutError") {
      throw new ApiError("Request timed out — check that the LOOP service is responsive.", 408, "timeout");
    }
    throw err;
  }
  cleanup();

  // If the backend restarted with a new per-install token, refresh once and retry.
  if ((res.status === 401 || res.status === 403) && !retried) {
    return executeFetch<T>(path, init, true);
  }
  if (!res.ok) {
    let detail = res.statusText;
    let code: string | undefined;
    try {
      const data = await res.json();
      detail = data.detail ?? data.message ?? detail;
      code = typeof data.error === "string" ? data.error : undefined;
    } catch {}
    throw new ApiError(typeof detail === "string" ? detail : JSON.stringify(detail), res.status, code);
  }
  if (method !== "GET" && method !== "HEAD") {
    invalidateApiCache();
  }
  if (res.status === 204) return undefined as T;
  const ct = res.headers.get("content-type") ?? "";
  if (ct.includes("application/json")) return (await res.json()) as T;
  return (await res.text()) as unknown as T;
}

// eslint-disable-next-line @typescript-eslint/no-explicit-any
export async function api<T = any>(path: string, init?: ApiOptions): Promise<T> {
  const method = (init?.method ?? "GET").toUpperCase();
  const isGet = method === "GET" && init?.json === undefined && !init?.signal;
  if (!isGet) {
    return executeFetch<T>(path, init);
  }

  const ttl = init?.cacheTtl ?? 0;
  if (ttl > 0) {
    const cached = getCache.get(path);
    if (cached && cached.expiresAt > Date.now()) {
      return cached.data as T;
    }
  }

  const dedupe = init?.dedupe !== false;
  if (dedupe) {
    const pending = inFlightGets.get(path);
    if (pending) return pending as Promise<T>;
  }

  const req = executeFetch<T>(path, init)
    .then((data) => {
      if (ttl > 0) {
        getCache.set(path, { data, expiresAt: Date.now() + ttl });
      }
      return data;
    })
    .finally(() => {
      if (dedupe) inFlightGets.delete(path);
    });

  if (dedupe) inFlightGets.set(path, req);
  return req;
}

/** Convenience helper for short-TTL cached GET calls (e.g. dashboards/catalogs). */
// eslint-disable-next-line @typescript-eslint/no-explicit-any
export function apiCached<T = any>(path: string, ttlMs = DEFAULT_CACHE_TTL_MS): Promise<T> {
  return api<T>(path, { cacheTtl: ttlMs });
}

async function uploadForm<T>(path: string, form: FormData, retried = false): Promise<T> {
  const headers = await authHeaders(undefined, retried);
  const res = await fetch(`${BASE}${path}`, { method: "POST", headers, body: form });
  if ((res.status === 401 || res.status === 403) && !retried) {
    return uploadForm<T>(path, form, true);
  }
  if (!res.ok) {
    let detail = res.statusText;
    try {
      const data = await res.json();
      detail = data.detail ?? data.message ?? detail;
    } catch {
      try {
        detail = await res.text();
      } catch {}
    }
    throw new ApiError(typeof detail === "string" ? detail : JSON.stringify(detail), res.status);
  }
  invalidateApiCache();
  return (await res.json()) as T;
}

// eslint-disable-next-line @typescript-eslint/no-explicit-any
export async function uploadFiles(path: string, files: File[]): Promise<any> {
  const form = new FormData();
  for (const f of files) form.append("files", f, f.name);
  return uploadForm(path, form);
}

// eslint-disable-next-line @typescript-eslint/no-explicit-any
export async function uploadOne(path: string, file: File): Promise<any> {
  const form = new FormData();
  form.append("file", file, file.name);
  return uploadForm(path, form);
}

/**
 * Stream chat via SSE. Returns the final result object.
 * onToken receives text deltas; onDone receives the final payload.
 */
// eslint-disable-next-line @typescript-eslint/no-explicit-any
export async function streamChat(
  body: Record<string, unknown>,
  handlers: { onToken?: (t: string) => void; onTool?: (e: any) => void; onDone?: (r: any) => void },
  signal?: AbortSignal,
): Promise<any> {
  const headers = await authHeaders({ "Content-Type": "application/json" });
  const res = await fetch(`${BASE}/api/chat/stream`, {
    method: "POST",
    headers,
    body: JSON.stringify(body),
    signal,
  });
  if (!res.ok || !res.body) {
    let msg = `HTTP ${res.status}`;
    try {
      msg = (await res.json()).detail ?? msg;
    } catch {}
    throw new ApiError(msg, res.status);
  }
  const reader = res.body.getReader();
  const decoder = new TextDecoder();
  let buffer = "";
  let final: unknown = null;
  let streamError: string | null = null;

  const processChunk = (raw: string) => {
    for (const line of raw.split("\n")) {
      if (!line.startsWith("data: ")) continue;
      try {
        const evt = JSON.parse(line.slice(6));
        if (evt.token) handlers.onToken?.(evt.token);
        if (evt.tool) handlers.onTool?.(evt.tool);
        if (evt.error && !evt.done) streamError = String(evt.error);
        if (evt.done) {
          final = evt.result;
          handlers.onDone?.(evt.result);
        }
      } catch {
        // Ignore malformed SSE frame fragments
      }
    }
  };

  try {
    for (;;) {
      const { done, value } = await reader.read();
      if (done) break;
      buffer += decoder.decode(value, { stream: true });
      let idx: number;
      while ((idx = buffer.indexOf("\n\n")) >= 0) {
        const raw = buffer.slice(0, idx);
        buffer = buffer.slice(idx + 2);
        processChunk(raw);
      }
    }
    // Flush decoder & any trailing frame without a double-newline terminator
    buffer += decoder.decode();
    if (buffer.trim()) processChunk(buffer);
  } finally {
    try {
      reader.releaseLock();
    } catch {}
  }

  if (final === null) {
    throw new ApiError(streamError || "Stream ended without a result", 500);
  }
  return final;
}

/**
 * WebSocket connection with the LOOP token and automatic exponential-backoff reconnect.
 * In dev (port != 8765) connects to the backend port.
 */
export async function openEvents(
  // eslint-disable-next-line @typescript-eslint/no-explicit-any
  onEvent: (e: any) => void,
  onStatus?: (connected: boolean) => void,
): Promise<{ close: () => void }> {
  let closed = false;
  let attempt = 0;
  let ws: WebSocket | null = null;
  let retryTimer: ReturnType<typeof setTimeout> | null = null;

  const resolveHost = () => {
    let host = window.location.host;
    const envUrl = process.env.NEXT_PUBLIC_LOOP_API;
    if (envUrl) {
      try {
        host = new URL(envUrl).host;
      } catch {}
    } else if (window.location.port && window.location.port !== "8765") {
      host = `${window.location.hostname}:8765`;
    }
    return host;
  };

  const connect = async (forceRefreshToken = false) => {
    if (closed) return;
    let t: string;
    try {
      t = await getToken(forceRefreshToken);
    } catch {
      onStatus?.(false);
      scheduleReconnect();
      return;
    }
    if (closed) return;
    const proto = window.location.protocol === "https:" ? "wss" : "ws";
    const socket = new WebSocket(`${proto}://${resolveHost()}/ws?token=${encodeURIComponent(t)}`);
    ws = socket;

    socket.onopen = () => {
      if (closed) {
        socket.close();
        return;
      }
      attempt = 0;
      onStatus?.(true);
    };

    socket.onmessage = (m) => {
      try {
        onEvent(JSON.parse(m.data));
      } catch {}
    };

    socket.onclose = (ev) => {
      if (ws === socket) ws = null;
      onStatus?.(false);
      if (closed) return;
      // 4401 = token mismatch (backend may have restarted with a new token)
      scheduleReconnect(ev.code === 4401);
    };

    socket.onerror = () => {
      // onclose fires right after onerror and handles reconnect.
    };
  };

  const scheduleReconnect = (refreshToken = false) => {
    if (closed || retryTimer) return;
    const delay = Math.min(15000, 1000 * 2 ** attempt);
    attempt = Math.min(attempt + 1, 5);
    retryTimer = setTimeout(() => {
      retryTimer = null;
      void connect(refreshToken);
    }, delay);
  };

  await connect(false);

  return {
    close: () => {
      closed = true;
      if (retryTimer) {
        clearTimeout(retryTimer);
        retryTimer = null;
      }
      if (ws) {
        ws.onopen = null;
        ws.onmessage = null;
        ws.onclose = null;
        ws.onerror = null;
        try {
          ws.close();
        } catch {}
        ws = null;
      }
    },
  };
}

export function fmtBytes(n: number): string {
  if (!n || !Number.isFinite(n) || n < 0) return "0 B";
  const units = ["B", "KB", "MB", "GB", "TB"];
  let i = 0;
  let v = n;
  while (v >= 1024 && i < units.length - 1) {
    v /= 1024;
    i++;
  }
  return `${v.toFixed(i === 0 ? 0 : 1)} ${units[i]}`;
}

function parseIsoMs(iso?: string | null): number | null {
  if (!iso) return null;
  const normalized = iso.endsWith("Z") || /[+-]\d{2}:?\d{2}$/.test(iso) ? iso : `${iso}Z`;
  const ms = new Date(normalized).getTime();
  return Number.isFinite(ms) ? ms : null;
}

export function fmtTime(iso?: string | null): string {
  if (!iso) return "—";
  const ms = parseIsoMs(iso);
  if (ms === null) return iso;
  return new Date(ms).toLocaleString(undefined, { month: "short", day: "numeric", hour: "2-digit", minute: "2-digit" });
}

export function relTime(iso?: string | null): string {
  if (!iso) return "—";
  const ms = parseIsoMs(iso);
  if (ms === null) return iso;
  const diff = (Date.now() - ms) / 1000;
  if (diff < 0) {
    const abs = Math.abs(diff);
    if (abs < 60) return "in <1m";
    if (abs < 3600) return `in ${Math.floor(abs / 60)}m`;
    if (abs < 86400) return `in ${Math.floor(abs / 3600)}h`;
    return `in ${Math.floor(abs / 86400)}d`;
  }
  if (diff < 60) return "just now";
  if (diff < 3600) return `${Math.floor(diff / 60)}m ago`;
  if (diff < 86400) return `${Math.floor(diff / 3600)}h ago`;
  return `${Math.floor(diff / 86400)}d ago`;
}
