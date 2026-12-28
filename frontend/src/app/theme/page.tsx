"use client";

import React, { useCallback, useEffect, useState } from "react";
import { Palette, Check, Download, Upload, Save, Trash2, RefreshCw } from "lucide-react";
import { api } from "@/lib/api";
import { useApp } from "@/lib/store";

const EDIT_KEYS = [
  "bg", "surface", "border", "text", "muted", "accent", "accent_text",
  "success", "error", "warning", "border_radius",
  "syntax_keyword", "syntax_string", "syntax_comment", "syntax_number", "syntax_function",
];

export default function ThemePage() {
  const app = useApp();
  const [themes, setThemes] = useState<any[]>([]);
  const [active, setActive] = useState("");
  const [name, setName] = useState("My theme");
  const [tokens, setTokens] = useState<any>({});
  const [busy, setBusy] = useState(false);

  const load = useCallback(async () => {
    try {
      const data = await api<any>("/api/themes");
      setThemes(data.themes);
      setActive(data.active);
      const current = data.themes.find((t: any) => t.id === data.active);
      if (current) setTokens(current.tokens);
    } catch (e: any) {
      app.toast(e.message, "error");
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  useEffect(() => { load(); }, [load]);

  const activate = async (id: string) => {
    try {
      await api(`/api/themes/${id}/activate`, { method: "POST" });
      setActive(id);
      window.dispatchEvent(new Event("loop:theme-changed"));
      app.toast(`Theme: ${id}`, "ok");
    } catch (e: any) {
      app.toast(e.message, "error");
    }
  };

  const save = async () => {
    setBusy(true);
    try {
      const saved = await api<any>("/api/themes", { method: "POST", json: { name, tokens } });
      app.toast(`Saved ${saved.name}`, "ok");
      await load();
    } catch (e: any) {
      app.toast(e.message, "error");
    } finally {
      setBusy(false);
    }
  };

  const exportTheme = async () => {
    try {
      const data = await api<any>(`/api/themes/${active}/export`);
      const blob = new Blob([JSON.stringify(data, null, 2)], { type: "application/json" });
      const a = document.createElement("a");
      a.href = URL.createObjectURL(blob);
      a.download = `${active}.theme.json`;
      a.click();
      URL.revokeObjectURL(a.href);
    } catch (e: any) {
      app.toast(e.message, "error");
    }
  };

  const importTheme = async (file: File) => {
    try {
      const theme = JSON.parse(await file.text());
      await api("/api/themes/import", { method: "POST", json: { theme, activate: true } });
      window.dispatchEvent(new Event("loop:theme-changed"));
      await load();
      app.toast("Theme imported", "ok");
    } catch (e: any) {
      app.toast(e.message ?? "Could not import theme", "error");
    }
  };

  const remove = async (id: string) => {
    if (!confirm(`Delete theme "${id}"?`)) return;
    try {
      await api(`/api/themes/${id}`, { method: "DELETE" });
      await load();
      window.dispatchEvent(new Event("loop:theme-changed"));
    } catch (e: any) {
      app.toast(e.message, "error");
    }
  };

  const preview = () => {
    const root = document.documentElement;
    const map: Record<string, string> = {
      "--canvas": tokens.bg, "--bg": tokens.bg, "--surface": tokens.surface, "--rail": tokens.surface,
      "--inspector": tokens.surface, "--bg-elev": tokens.surface, "--border": tokens.border, "--line": tokens.border,
      "--text": tokens.text, "--ink": tokens.text, "--muted": tokens.muted, "--faint": tokens.muted,
      "--accent": tokens.accent, "--accent-text": tokens.accent_text, "--ok": tokens.success,
      "--danger": tokens.error, "--warn": tokens.warning, "--syntax-keyword": tokens.syntax_keyword,
      "--syntax-string": tokens.syntax_string, "--syntax-comment": tokens.syntax_comment,
      "--syntax-number": tokens.syntax_number, "--syntax-function": tokens.syntax_function,
    };
    for (const [k, v] of Object.entries(map)) if (v) root.style.setProperty(k, v);
  };

  return (
    <>
      <div className="topbar">
        <div>
          <div className="topbar-title">Themes</div>
          <div className="topbar-sub">One theme system for the GUI and CLI · 10 presets · custom themes · import / export JSON</div>
        </div>
        <div className="row gap-8">
          <button className="btn" onClick={load}><RefreshCw size={13} /> Refresh</button>
          <button className="btn" onClick={exportTheme}><Download size={13} /> Export</button>
          <label className="btn" style={{ cursor: "pointer" }}>
            <Upload size={13} /> Import
            <input type="file" accept="application/json,.json" hidden onChange={(e) => e.target.files?.[0] && importTheme(e.target.files[0])} />
          </label>
        </div>
      </div>

      <div className="workspace">
        <div className="workspace-pad">
          <div className="grid grid-2">
            <div>
              <div className="row gap-8" style={{ marginBottom: 10 }}>
                <Palette size={15} /> <span className="strong small">Presets &amp; saved themes</span>
              </div>
              <div style={{ display: "flex", flexDirection: "column", gap: 8 }}>
                {themes.map((t) => (
                  <div key={t.id} className="card" style={{ padding: 12, borderColor: t.active ? "color-mix(in srgb, var(--accent) 50%, var(--border))" : undefined }}>
                    <div className="row-between">
                      <div className="row gap-8" style={{ minWidth: 0 }}>
                        <span style={{ width: 16, height: 16, borderRadius: 5, background: t.tokens.accent, border: `1px solid ${t.tokens.border}` }} />
                        <span className="small strong truncate">{t.name}</span>
                        <span className="tiny faint mono">{t.id}</span>
                        {!t.builtin && <span className="badge tiny">custom</span>}
                      </div>
                      <div className="row gap-4">
                        {t.active ? (
                          <span className="badge badge-ok tiny"><Check size={9} /> active</span>
                        ) : (
                          <button className="btn btn-sm" onClick={() => activate(t.id)}>Use</button>
                        )}
                        {!t.builtin && (
                          <button className="icon-btn icon-btn-sm" style={{ color: "var(--danger)" }} onClick={() => remove(t.id)} aria-label="Delete theme"><Trash2 size={13} /></button>
                        )}
                      </div>
                    </div>
                  </div>
                ))}
              </div>
            </div>

            <div className="card">
              <div className="strong small" style={{ marginBottom: 10 }}>Theme editor</div>
              <div className="field">
                <label className="field-label">Theme name</label>
                <input className="input" value={name} onChange={(e) => setName(e.target.value)} />
              </div>
              <div className="grid grid-2">
                {EDIT_KEYS.map((key) => (
                  <div className="field" key={key}>
                    <label className="field-label mono" style={{ fontSize: 10.5 }}>{key}</label>
                    <div className="row gap-4">
                      {/^(#|rgb|hsl)/.test(tokens[key] ?? "") && (
                        <input
                          type="color"
                          value={tokens[key]}
                          onChange={(e) => setTokens({ ...tokens, [key]: e.target.value })}
                          style={{ width: 30, height: 30, border: "none", background: "none" }}
                        />
                      )}
                      <input className="input mono" value={tokens[key] ?? ""} onChange={(e) => setTokens({ ...tokens, [key]: e.target.value })} />
                    </div>
                  </div>
                ))}
              </div>
              <div className="row gap-8 mt-12">
                <button className="btn" onClick={preview}>Live preview</button>
                <button className="btn btn-primary" onClick={save} disabled={busy}>
                  {busy ? <span className="spinner" /> : <Save size={13} />} Save theme
                </button>
              </div>
              <div className="tiny faint mt-8">Live preview applies tokens to this window. Saved themes are shared with the CLI (`/theme`).</div>
            </div>
          </div>
        </div>
      </div>
    </>
  );
}
