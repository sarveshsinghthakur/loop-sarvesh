"use client";

import React, { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { useRouter } from "next/navigation";
import { Search, CornerDownLeft, Command } from "lucide-react";
import { api } from "@/lib/api";
import { useApp } from "@/lib/store";

export type PalettePage = { href: string; label: string; group?: string };

type Item = {
  id: string;
  label: string;
  hint?: string;
  section: string;
  run: () => void | Promise<void>;
};

/**
 * Global command center (Ctrl+K / Cmd+K).
 *
 * Searches pages, slash commands, recent chats and agents in one list.
 * Slash commands run through the same backend the CLI uses, so they behave the same.
 */
export function CommandPalette({
  open,
  onClose,
  pages,
}: {
  open: boolean;
  onClose: () => void;
  pages: PalettePage[];
}) {
  const app = useApp();
  const router = useRouter();
  const [query, setQuery] = useState("");
  const [active, setActive] = useState(0);
  const [commands, setCommands] = useState<any[]>([]);
  const [chats, setChats] = useState<any[]>([]);
  const [busy, setBusy] = useState(false);
  const inputRef = useRef<HTMLInputElement | null>(null);
  const listRef = useRef<HTMLDivElement | null>(null);

  useEffect(() => {
    if (!open) return;
    setQuery("");
    setActive(0);
    window.setTimeout(() => inputRef.current?.focus(), 30);
    if (commands.length === 0) {
      api<any>("/api/commands")
        .then((res) => setCommands(res?.commands ?? []))
        .catch(() => {});
    }
    api<any[]>("/api/chat/conversations")
      .then((list) => setChats((list ?? []).slice(0, 8)))
      .catch(() => {});
  }, [open, commands.length]);

  const go = useCallback(
    (href: string) => {
      onClose();
      router.push(href);
    },
    [onClose, router],
  );

  const runCommand = useCallback(
    async (text: string) => {
      setBusy(true);
      try {
        const res = await api<any>("/api/commands/execute", {
          method: "POST",
          json: { text, conversation_id: app.conversationId },
        });
        if (res?.output) app.toast(res.output.slice(0, 400), res.ok === false ? "error" : "ok");
        else app.toast(res?.ok === false ? "Command failed" : "Command ran", res?.ok === false ? "error" : "ok");
        if (res?.data && (res.command === "model" || res.command === "provider" || res.command === "theme")) {
          window.dispatchEvent(new CustomEvent("loop:state-changed"));
        }
        onClose();
      } catch (e: any) {
        app.toast(e.message, "error");
      } finally {
        setBusy(false);
      }
    },
    [app, onClose],
  );

  const items = useMemo<Item[]>(() => {
    const q = query.trim().toLowerCase();
    const all: Item[] = [
      ...pages.map((p) => ({
        id: `page:${p.href}`,
        label: p.label,
        hint: p.href,
        section: "Pages",
        run: () => {
          go(p.href);
          if (p.href === "/") {
            // "New Chat" must also clear the current conversation.
            window.setTimeout(() => window.dispatchEvent(new CustomEvent("loop:new-chat")), 180);
          }
        },
      })),
      ...commands.map((c: any) => ({
        id: `cmd:${c.name}`,
        label: `/ ${c.name}`,
        hint: c.description,
        section: "Commands",
        run: () => runCommand(`/${c.name}`),
      })),
      ...(app.agents ?? []).map((a: any) => ({
        id: `agent:${a.id}`,
        label: a.name,
        hint: a.description ?? "agent",
        section: "Agents",
        run: () => {
          app.setAgent(a.id);
          go("/");
        },
      })),
      ...chats.map((c: any) => ({
        id: `chat:${c.id}`,
        label: c.title || "Untitled chat",
        hint: "recent chat",
        section: "Chats",
        run: () => {
          app.setConversationId(c.id);
          app.setConversationTitle(c.title || "");
          go("/");
        },
      })),
    ];
    if (!q) return all;
    return all.filter((i) => `${i.label} ${i.hint ?? ""} ${i.section}`.toLowerCase().includes(q));
  }, [pages, commands, chats, app, query, go, runCommand]);

  useEffect(() => {
    if (active >= items.length) setActive(0);
  }, [items.length, active]);

  const onKeyDown = (e: React.KeyboardEvent) => {
    if (e.key === "Escape") {
      e.preventDefault();
      onClose();
      return;
    }
    if (e.key === "ArrowDown") {
      e.preventDefault();
      setActive((i) => Math.min(items.length - 1, i + 1));
      return;
    }
    if (e.key === "ArrowUp") {
      e.preventDefault();
      setActive((i) => Math.max(0, i - 1));
      return;
    }
    if (e.key === "Enter") {
      e.preventDefault();
      const item = items[active];
      if (item) void item.run();
    }
  };

  useEffect(() => {
    const el = listRef.current?.querySelector<HTMLElement>(`[data-index="${active}"]`);
    el?.scrollIntoView({ block: "nearest" });
  }, [active]);

  if (!open) return null;

  let lastSection = "";

  return (
    <div className="palette-backdrop" role="presentation" onMouseDown={onClose}>
      <div
        className="palette"
        role="dialog"
        aria-modal="true"
        aria-label="Command center"
        onMouseDown={(e) => e.stopPropagation()}
      >
        <div className="palette-head">
          <Search size={16} aria-hidden="true" />
          <input
            ref={inputRef}
            className="palette-input"
            value={query}
            onChange={(e) => {
              setQuery(e.target.value);
              setActive(0);
            }}
            onKeyDown={onKeyDown}
            placeholder="Search pages, commands, agents and chats…"
            aria-label="Search the command center"
            autoComplete="off"
            spellCheck={false}
          />
          <span className="palette-kbd">
            <Command size={11} /> K
          </span>
        </div>

        <div className="palette-list" ref={listRef} role="listbox" aria-label="Results">
          {busy && <div className="palette-empty"><span className="spinner" /> Running…</div>}
          {!busy && items.length === 0 && <div className="palette-empty">No match for “{query}”.</div>}
          {!busy &&
            items.map((item, i) => {
              const header = item.section !== lastSection ? item.section : "";
              lastSection = item.section;
              return (
                <React.Fragment key={item.id}>
                  {header && <div className="palette-section">{header}</div>}
                  <button
                    type="button"
                    data-index={i}
                    role="option"
                    aria-selected={i === active}
                    className={`palette-item${i === active ? " active" : ""}`}
                    onMouseEnter={() => setActive(i)}
                    onClick={() => void item.run()}
                  >
                    <span className="palette-item-label">{item.label}</span>
                    {item.hint && <span className="palette-item-hint">{item.hint}</span>}
                    {i === active && <CornerDownLeft size={12} className="palette-enter" aria-hidden="true" />}
                  </button>
                </React.Fragment>
              );
            })}
        </div>

        <div className="palette-foot">
          <span>↑↓ move</span>
          <span>↵ run</span>
          <span>esc close</span>
        </div>
      </div>
    </div>
  );
}
