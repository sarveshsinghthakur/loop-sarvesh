"use client";

import React, { useCallback, useEffect, useState } from "react";
import { Shapes, Search, Upload, RefreshCw } from "lucide-react";
import { api } from "@/lib/api";
import { useApp } from "@/lib/store";
import Icon from "@/components/Icon";

export default function IconsPage() {
  const app = useApp();
  const [registry, setRegistry] = useState<any[]>([]);
  const [results, setResults] = useState<any[]>([]);
  const [query, setQuery] = useState("");
  const [uploadName, setUploadName] = useState("");
  const [uploadSvg, setUploadSvg] = useState("");
  const [uploadEntity, setUploadEntity] = useState("");
  const [loading, setLoading] = useState(true);

  const load = useCallback(async () => {
    setLoading(true);
    try {
      setRegistry(await api<any[]>("/api/icons/registry"));
    } catch (e: any) {
      app.toast(e.message, "error");
    } finally {
      setLoading(false);
    }
  }, [app]);

  useEffect(() => {
    load();
  }, [load]);

  const search = async () => {
    try {
      setResults(await api<any[]>(`/api/icons/search?q=${encodeURIComponent(query)}`));
    } catch (e: any) {
      app.toast(e.message, "error");
    }
  };

  const upload = async () => {
    if (!uploadName.trim() || !uploadSvg.trim()) return app.toast("Name and SVG are required", "error");
    try {
      await api("/api/icons/upload", {
        method: "POST",
        json: { name: uploadName.trim(), svg: uploadSvg.trim(), entity: uploadEntity.trim() },
      });
      app.toast("Icon uploaded", "ok");
      setUploadName("");
      setUploadSvg("");
      setUploadEntity("");
      load();
    } catch (e: any) {
      app.toast(e.message, "error");
    }
  };

  const setOverride = async (entity: string, icon: string) => {
    try {
      await api("/api/icons/override", { method: "POST", json: { entity, icon } });
      app.toast(`Icon updated for ${entity}`, "ok");
      load();
    } catch (e: any) {
      app.toast(e.message, "error");
    }
  };

  return (
    <>
      <div className="topbar">
        <div>
          <div className="topbar-title">Icons</div>
          <div className="topbar-sub">Centralized, cached icon registry — Iconify SVGs and custom uploads</div>
        </div>
        <button className="btn" onClick={load}><RefreshCw size={13} /> Refresh</button>
      </div>
      <div className="workspace">
        <div className="workspace-pad">
          <div className="card" style={{ marginBottom: 16 }}>
            <div className="row gap-8" style={{ marginBottom: 10 }}>
              <Search size={14} />
              <input className="input grow" value={query} onChange={(e) => setQuery(e.target.value)} placeholder="Search icons (e.g. github, mail, database)" />
              <button className="btn btn-primary" onClick={search}>Search</button>
            </div>
            {results.length > 0 && (
              <div className="row wrap gap-8">
                {results.map((r) => (
                  <div key={r.icon} className="card" style={{ padding: 8, width: 92, textAlign: "center" }}>
                    <Icon icon={r.icon} size={24} />
                    <div className="tiny faint mono" style={{ marginTop: 6, wordBreak: "break-all" }}>{r.icon}</div>
                  </div>
                ))}
              </div>
            )}
          </div>

          <div className="card" style={{ marginBottom: 16 }}>
            <div className="strong" style={{ marginBottom: 8 }}>Upload custom SVG</div>
            <div className="field"><label className="field-label">Name</label><input className="input" value={uploadName} onChange={(e) => setUploadName(e.target.value)} /></div>
            <div className="field"><label className="field-label">Entity (optional)</label><input className="input" value={uploadEntity} onChange={(e) => setUploadEntity(e.target.value)} /></div>
            <div className="field"><label className="field-label">SVG</label><textarea className="input" rows={4} value={uploadSvg} onChange={(e) => setUploadSvg(e.target.value)} /></div>
            <button className="btn btn-primary" onClick={upload}><Upload size={13} /> Upload</button>
          </div>

          {loading ? (
            <div className="row gap-8 muted small"><span className="spinner" /> Loading…</div>
          ) : (
            <div className="grid grid-4">
              {registry.map((r) => (
                <div key={r.entity} className="card" style={{ padding: 10, textAlign: "center" }}>
                  <Icon icon={r.icon} size={28} fallback={<Shapes size={28} />} />
                  <div className="strong small mt-8">{r.name}</div>
                  <div className="tiny faint mono">{r.entity}</div>
                  <div className="tiny faint">{r.category}</div>
                  <button className="btn btn-sm mt-8" onClick={() => {
                    const icon = prompt("Icon key", r.icon);
                    if (icon) setOverride(r.entity, icon);
                  }}>Override</button>
                </div>
              ))}
            </div>
          )}
        </div>
      </div>
    </>
  );
}