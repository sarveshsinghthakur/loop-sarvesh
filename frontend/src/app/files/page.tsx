"use client";

import React, { useCallback, useEffect, useRef, useState } from "react";
import {
  FolderOpen, Plus, Trash2, RefreshCw, Upload, FileText, ChevronRight,
  ShieldCheck, Folder, HardDrive,
} from "lucide-react";
import { api, fmtBytes, uploadOne, ApiError } from "@/lib/api";
import { useApp } from "@/lib/store";

export default function FilesPage() {
  const app = useApp();
  const [dirs, setDirs] = useState<string[]>([]);
  const [newDir, setNewDir] = useState("");
  const [browse, setBrowse] = useState("");
  const [list, setList] = useState<string[]>([]);
  const [recursive, setRecursive] = useState(false);
  const [loading, setLoading] = useState(false);
  const [uploading, setUploading] = useState(false);
  const [dragOver, setDragOver] = useState(false);
  const fileRef = useRef<HTMLInputElement>(null);

  const loadDirs = useCallback(async () => {
    try {
      const res = await api<{ allowed_dirs: string[] }>("/api/files/allowed-dirs");
      setDirs(res.allowed_dirs);
    } catch (e: any) {
      app.toast(e.message, "error");
    }
  }, [app]);

  useEffect(() => {
    loadDirs();
  }, [loadDirs]);

  const addDir = async () => {
    const p = newDir.trim();
    if (!p) return;
    try {
      await api("/api/files/allowed-dirs", { method: "POST", json: { path: p } });
      app.toast(`Authorized ${p}`, "ok");
      setNewDir("");
      loadDirs();
      if (!browse) setBrowse(p);
    } catch (e: any) {
      app.toast(e.message, "error");
    }
  };

  const removeDir = async (p: string) => {
    if (!confirm(`Remove authorization for:\n${p}\n\nLOOP will no longer be able to read files here.`)) return;
    try {
      await api(`/api/files/allowed-dirs?path=${encodeURIComponent(p)}`, { method: "DELETE" });
      app.toast("Authorization removed", "ok");
      loadDirs();
    } catch (e: any) {
      app.toast(e.message, "error");
    }
  };

  const browseDir = async (p?: string) => {
    const target = (p ?? browse).trim();
    if (!target) return app.toast("Select or enter an authorized directory", "info");
    setBrowse(target);
    setLoading(true);
    try {
      const res = await api<{ files: string[] }>(
        `/api/files/list?path=${encodeURIComponent(target)}&recursive=${recursive}`,
      );
      setList(res.files);
    } catch (e: any) {
      app.toast(e.message, "error");
      setList([]);
    } finally {
      setLoading(false);
    }
  };

  const scanFile = async (f: string) => {
    try {
      await api("/api/security/scans", { method: "POST", json: { path: f, recursive: false, source: "local" } });
      app.toast("Scan started — see Security Scanner", "ok");
    } catch (e: any) {
      app.toast(e.message, "error");
    }
  };

  const upload = async (files: FileList | File[]) => {
    setUploading(true);
    try {
      for (const f of Array.from(files)) {
        const res = await uploadOne("/api/files/upload", f);
        app.toast(`Uploaded ${f.name} (${fmtBytes(res.size)})`, "ok");
      }
      if (browse) browseDir();
    } catch (e: any) {
      app.toast(e.message ?? "Upload failed", "error");
    } finally {
      setUploading(false);
    }
  };

  return (
    <>
      <div className="topbar">
        <div>
          <div className="topbar-title">File Manager</div>
          <div className="topbar-sub">Explicitly authorize directories · LOOP can only read approved paths</div>
        </div>
        <button className="btn" onClick={loadDirs}><RefreshCw size={13} /> Refresh</button>
      </div>

      <div className="workspace">
        <div className="workspace-pad">
          <h1 className="page-title">Authorized directories</h1>
          <p className="page-desc">
            LOOP enforces an allowlist at the resolver level — path traversal and symlinks that escape an authorized
            directory are rejected. Uploads and sanitized outputs live in LOOP-managed folders.
          </p>

          <div className="card" style={{ marginBottom: 18 }}>
            <div className="row gap-8 wrap">
              <div className="grow" style={{ minWidth: 260 }}>
                <input
                  className="input mono"
                  placeholder="C:\Users\You\Downloads\project"
                  value={newDir}
                  onChange={(e) => setNewDir(e.target.value)}
                  onKeyDown={(e) => e.key === "Enter" && addDir()}
                />
              </div>
              <button className="btn btn-primary" onClick={addDir}><Plus size={13} /> Authorize directory</button>
              <input
                ref={fileRef}
                type="file"
                multiple
                hidden
                onChange={(e) => {
                  if (e.target.files?.length) upload(e.target.files);
                  e.target.value = "";
                }}
              />
              <button className="btn" onClick={() => fileRef.current?.click()} disabled={uploading}>
                {uploading ? <span className="spinner" /> : <Upload size={13} />} Upload files
              </button>
            </div>

            {dirs.length === 0 ? (
              <div className="small muted mt-12">No directories authorized yet. Add one above, or run <span className="mono">loop files allow &lt;path&gt;</span>.</div>
            ) : (
              <div style={{ display: "flex", flexDirection: "column", gap: 6, marginTop: 12 }}>
                {dirs.map((d) => (
                  <div
                    key={d}
                    className="row-between"
                    style={{ padding: "9px 10px", borderRadius: 14, background: "var(--surface-soft)", border: "1px solid var(--line)" }}
                  >
                    <button
                      className="row gap-8 grow"
                      style={{ background: "none", border: "none", color: "var(--text)", cursor: "pointer", textAlign: "left", minWidth: 0 }}
                      onClick={() => browseDir(d)}
                      title="Browse"
                    >
                      <FolderOpen size={15} style={{ flexShrink: 0 }} />
                      <span className="mono small truncate">{d}</span>
                    </button>
                    <div className="row gap-4">
                      <button type="button" className="btn btn-sm" onClick={() => browseDir(d)}>Browse <ChevronRight size={12} /></button>
                      <button type="button" className="icon-btn icon-btn-sm" style={{ color: "var(--error)" }} onClick={() => removeDir(d)} aria-label={`Revoke access to ${d}`} title="Revoke">
                        <Trash2 size={14} />
                      </button>
                    </div>
                  </div>
                ))}
              </div>
            )}
          </div>

          {/* Drop zone */}
          <div
            className="card"
            style={{
              marginBottom: 18,
              borderStyle: "dashed",
              textAlign: "center",
              padding: 26,
              borderColor: dragOver ? "var(--ink)" : undefined,
              background: dragOver ? "var(--surface-soft)" : undefined,
            }}
            onDragOver={(e) => { e.preventDefault(); setDragOver(true); }}
            onDragLeave={() => setDragOver(false)}
            onDrop={(e) => {
              e.preventDefault();
              setDragOver(false);
              if (e.dataTransfer.files?.length) upload(e.dataTransfer.files);
            }}
          >
            <div className="empty-icon"><Upload size={20} /></div>
            <div className="strong" style={{ color: "var(--text)" }}>Drop files here to upload</div>
            <div className="small muted mt-8">Files are copied into LOOP&apos;s controlled uploads folder, then scanned in place. Nothing is executed.</div>
          </div>

          {/* Browser */}
          <div className="card" style={{ padding: 0, overflow: "hidden" }}>
            <div className="row-between" style={{ padding: "12px 14px", borderBottom: "1px solid var(--border)" }}>
              <div className="row gap-8">
                <HardDrive size={16} />
                <span className="strong">Files</span>
                {list.length > 0 && <span className="badge">{list.length}</span>}
              </div>
              <label className="row gap-4 small muted" style={{ cursor: "pointer" }}>
                <input type="checkbox" checked={recursive} onChange={(e) => { setRecursive(e.target.checked); if (browse) browseDir(); }} /> recursive
              </label>
            </div>
            {loading ? (
              <div className="row gap-8 muted small" style={{ padding: 16 }}><span className="spinner" /> Listing…</div>
            ) : !browse ? (
              <div className="small muted" style={{ padding: 16 }}>Choose a directory above to browse its files.</div>
            ) : list.length === 0 ? (
              <div className="row gap-8 small muted" style={{ padding: 16 }}><FileText size={14} /> No files found in <span className="mono">{browse}</span></div>
            ) : (
              <div style={{ maxHeight: 460, overflowY: "auto" }}>
                <table className="table">
                  <thead><tr><th>File</th><th style={{ width: 180 }}></th></tr></thead>
                  <tbody>
                    {list.map((f) => (
                      <tr key={f}>
                        <td>
                          <div className="row gap-8">
                            <FileText size={13} style={{ color: "var(--text-faint)", flexShrink: 0 }} />
                            <span className="mono tiny truncate" title={f}>{f}</span>
                          </div>
                        </td>
                        <td style={{ textAlign: "right" }}>
                          <button className="btn btn-sm" onClick={() => scanFile(f)}><ShieldCheck size={11} /> Scan</button>
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
          </div>
        </div>
      </div>
    </>
  );
}
