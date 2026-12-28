"use client";

import React, { useCallback, useEffect, useState } from "react";
import { Image as ImageIcon, Sparkles, Download, Trash2, KeyRound, RefreshCw } from "lucide-react";
import { api, getToken } from "@/lib/api";
import { useApp } from "@/lib/store";

const RATIOS = ["1:1", "16:9", "9:16", "4:3", "3:4", "3:2", "2:3"];

async function loadImage(name: string): Promise<string> {
  const token = await getToken();
  const res = await fetch(`/api/images/file/${encodeURIComponent(name)}`, { headers: { "X-LOOP-Token": token } });
  if (!res.ok) throw new Error("Image not found");
  return URL.createObjectURL(await res.blob());
}

export default function ImagesPage() {
  const app = useApp();
  const [cfg, setCfg] = useState<any>(null);
  const [prompt, setPrompt] = useState("");
  const [ratio, setRatio] = useState("1:1");
  const [key, setKey] = useState("");
  const [history, setHistory] = useState<any[]>([]);
  const [urls, setUrls] = useState<Record<string, string>>({});
  const [busy, setBusy] = useState(false);
  const [generating, setGenerating] = useState(false);

  const load = useCallback(async () => {
    try {
      const [c, h] = await Promise.all([api<any>("/api/images/config"), api<any[]>("/api/images/history")]);
      setCfg(c);
      setRatio(c.default_ratio || "1:1");
      setHistory(h);
      for (const item of h) {
        if (item.image_path && item.status === "done" && !urls[item.id]) {
          loadImage(item.image_path).then((url) => setUrls((prev) => ({ ...prev, [item.id]: url }))).catch(() => {});
        }
      }
    } catch (e: any) {
      app.toast(e.message, "error");
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  useEffect(() => { load(); }, [load]);

  const saveCfg = async (values: any) => {
    try {
      setCfg(await api<any>("/api/images/config", { method: "PUT", json: values }));
    } catch (e: any) {
      app.toast(e.message, "error");
    }
  };

  const saveKey = async () => {
    if (!key.trim()) return;
    try {
      await api("/api/images/key", { method: "POST", json: { api_key: key.trim() } });
      setKey("");
      load();
      app.toast("Image API key saved", "ok");
    } catch (e: any) {
      app.toast(e.message, "error");
    }
  };

  const generate = async () => {
    if (!prompt.trim()) return app.toast("Enter a prompt", "error");
    setBusy(true);
    setGenerating(true);
    try {
      await api("/api/images/generate", { method: "POST", json: { prompt, ratio } });
      setPrompt("");
      await load();
      app.toast("Image generated", "ok");
    } catch (e: any) {
      app.toast(e.message, "error");
    } finally {
      setBusy(false);
      setGenerating(false);
    }
  };

  const exportImage = async (item: any) => {
    const folder = window.prompt("Export to authorized folder (path):", "");
    if (!folder) return;
    if (!confirm(`Copy this image into ${folder}?`)) return;
    try {
      await api(`/api/images/${item.id}/export`, { method: "POST", json: { folder, approved: true } });
      app.toast("Image exported", "ok");
    } catch (e: any) {
      app.toast(e.message, "error");
    }
  };

  const remove = async (item: any) => {
    if (!confirm("Delete this image?")) return;
    try {
      await api(`/api/images/${item.id}`, { method: "DELETE" });
      await load();
    } catch (e: any) {
      app.toast(e.message, "error");
    }
  };

  return (
    <>
      <div className="topbar">
        <div>
          <div className="topbar-title">Image Generation</div>
          <div className="topbar-sub">Text-to-image with configurable providers · independent of the chat model</div>
        </div>
        <button className="btn" onClick={load}><RefreshCw size={13} /> Refresh</button>
      </div>
      <div className="workspace">
        <div className="workspace-pad">
          <div className="grid grid-2" style={{ alignItems: "start" }}>
            <div className="card">
              <div className="strong small" style={{ marginBottom: 10 }}>Generate</div>
              <div className="field">
                <label className="field-label">Prompt</label>
                <textarea className="textarea" rows={3} value={prompt} onChange={(e) => setPrompt(e.target.value)} placeholder="A lighthouse at dusk, minimal poster style, warm light" />
              </div>
              <div className="field">
                <label className="field-label">Aspect ratio</label>
                <div className="row wrap gap-4">
                  {RATIOS.map((r) => (
                    <button key={r} className={`badge tiny${ratio === r ? " badge-ok" : ""}`} style={{ cursor: "pointer" }} onClick={() => setRatio(r)}>{r}</button>
                  ))}
                </div>
              </div>
              <button className="btn btn-primary mt-8" onClick={generate} disabled={busy || !cfg?.has_key}>
                {busy ? <span className="spinner" /> : <Sparkles size={13} />} Generate
              </button>
              {!cfg?.has_key && <div className="tiny mt-8" style={{ color: "var(--warn)" }}>Add an API key for the selected provider first.</div>}
            </div>

            <div className="card">
              <div className="strong small" style={{ marginBottom: 10 }}>Provider</div>
              {cfg && (
                <>
                  <div className="field">
                    <label className="field-label">Provider</label>
                    <select
                      className="select"
                      value={cfg.provider}
                      onChange={(e) => saveCfg({ provider: e.target.value, model: cfg.providers[e.target.value]?.default_model })}
                    >
                      {Object.entries(cfg.providers).map(([id, p]: any) => <option key={id} value={id}>{p.label}</option>)}
                    </select>
                  </div>
                  <div className="grid grid-2">
                    <div className="field">
                      <label className="field-label">Model</label>
                      <input className="input mono" value={cfg.model} onChange={(e) => setCfg({ ...cfg, model: e.target.value })} onBlur={() => saveCfg({ model: cfg.model })} />
                    </div>
                    <div className="field">
                      <label className="field-label">Base URL (optional)</label>
                      <input className="input mono" value={cfg.base_url ?? ""} onChange={(e) => setCfg({ ...cfg, base_url: e.target.value })} onBlur={() => saveCfg({ base_url: cfg.base_url })} placeholder="provider default" />
                    </div>
                  </div>
                  <div className="field">
                    <label className="field-label">API key <KeyRound size={10} /></label>
                    <div className="row gap-4">
                      <input className="input" type="password" value={key} onChange={(e) => setKey(e.target.value)} placeholder={cfg.has_key ? "stored — enter to replace" : "provider key"} />
                      <button className="btn" onClick={saveKey}>Save</button>
                    </div>
                  </div>
                  <div className="tiny faint">Keys are encrypted locally. Image generation is separate from chat model selection.</div>
                </>
              )}
            </div>
          </div>

          <div className="row gap-8" style={{ margin: "22px 0 10px" }}>
            <ImageIcon size={15} /> <span className="strong small">History · {history.length}</span>
          </div>
          {history.length === 0 && !generating ? (
            <div className="small muted">No images yet.</div>
          ) : (
            <div className="grid grid-3">
              {generating && (
                <div className="card gen-card" style={{ padding: 10 }} aria-live="polite" aria-label="Creating image">
                  <div className={`gen-preview gen-ratio-${ratio.replace(":", "-")}`}>
                    <span className="gen-orb gen-orb-1" />
                    <span className="gen-orb gen-orb-2" />
                    <span className="gen-orb gen-orb-3" />
                    <span className="gen-scan" />
                    <span className="gen-label">Creating image…</span>
                  </div>
                  <div className="gen-line" style={{ width: "82%" }} />
                  <div className="gen-line" style={{ width: "56%" }} />
                  <div className="tiny faint">{cfg?.provider === "gemini" ? "Gemini" : cfg?.provider} · {ratio}</div>
                </div>
              )}
              {history.map((item) => (
                <div key={item.id} className="card img-card" style={{ padding: 10 }}>
                  {urls[item.id] ? (
                    // eslint-disable-next-line @next/next/no-img-element
                    <img className="img-reveal" src={urls[item.id]} alt={item.prompt} style={{ width: "100%", borderRadius: 10, border: "1px solid var(--border)" }} />
                  ) : (
                    <div className="empty-icon" style={{ margin: 0 }}><ImageIcon size={18} /></div>
                  )}
                  <div className="tiny muted mt-8 truncate" title={item.prompt}>{item.prompt}</div>
                  <div className="tiny faint">{item.provider} · {item.aspect_ratio} · {item.size}</div>
                  {item.error && <div className="tiny" style={{ color: "var(--danger)" }}>{item.error.slice(0, 120)}</div>}
                  <div className="row gap-4 mt-8">
                    <button className="btn btn-sm" onClick={() => exportImage(item)}><Download size={11} /> Export</button>
                    <button className="icon-btn icon-btn-sm" style={{ color: "var(--danger)" }} onClick={() => remove(item)} aria-label="Delete image"><Trash2 size={12} /></button>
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
