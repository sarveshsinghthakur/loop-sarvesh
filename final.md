# Loop AI Agent – Premium CLI/TUI Redux Plan

## Overview
Transform the existing **Loop** CLI/TUI into a premium, OpenCode‑style terminal AI agent with a fully‑featured, minimalist white‑and‑black UI, squircle‑rounded panels, auto‑scroll streaming chatbox, sliding sidebar, slash palette, provider‑aware model switching, custom provider/MCP/connector setup, themes, session restore, and Windows compatibility. The plan consolidates all **bug fixes**, **active development items**, and **new feature work** into a single, actionable roadmap.

---

## 1. Project Foundations
| Task | Description | Owner |
|------|-------------|-------|
| **1.1 Refactor theme system** | Rewrite `cli/ui/theme.py` to pure monochrome palettes (dark `#0a0a0a`/`#ffffff` + grays, light `#ffffff`/`#0a0a0a` + grays). Introduce squircle‑round via `border: round $color` (Textual verified). Add theme variables: `[$loop-dim]`, `[$loop-faint]`, `[$loop-user]`, `[$loop-tool]`, `[$foreground]`, `[$background]`, `[$text-muted]`, plus existing `[$primary]…[$error]`. | UI lead |
| **1.2 Register theme on app start** | Ensure `theme.register(app)` is called in `LoopApp.on_mount` (`app.py`). Verify `get_theme_variable_defaults()` returns correct defaults. | UI lead |
| **1.3 Keep existing ids/helpers intact** | All headless tests reference `app._scroll()`, `app._add()`, `app._turns`, `app._palette_mode`, `app.query_one("#composer", Composer)`, `#palette`, `app._topbar_text()`, `app._pick_model`, `app.session`, `app.theme in ("loop-dark","loop-light")`, `app._busy`, `app._workspace_authed`. Do not rename/delete these without updating every test that uses them. | UI lead |
| **1.4 Update `requirements.txt` / `pyproject.toml`** | Keep `langgraph>=1.0`, `langchain-core>=1.9.6`, `textual>=8.2.8`. No breaking changes to installed packages. | Build engineer |

---

## 2. Layout & Sidebar
### 2.1 Root container – Horizontal split
- **`LoopApp.compose`** yields a `Horizontal` root:
  - **`VerticalScroll#sidebar`** (width 30, collapsible, height = full).
  - **Main column** containing `#topbar`, `#conversation` (`VerticalScroll`), `#composer-area`, `#statusbar`.
- **Sidebar contents** (populated by `_refresh_chrome()`):
  - **Provider / Model** pill (`[$loop-user]` / `[$loop-dim]`).
  - **Context window** size & usage estimate (tokens / messages).
  - **MCP connected servers** – list of names + status icons (connected/disconnected).
  - **Connectors** count + quick enable/disable.
  - **Work loop** on/off toggle (button).
  - **Agent** status (idle / running / stopped).
  - **Prompt history** – count of recent prompts, “prompt given yet” badge, clickable list of last N prompts.
  - **Active workspace directory** path (truncated).
  - **Tools count** and recent tool activity icons.
  - **Scans / findings** summary.
  - **Collapse/expand** button (keyboard `Ctrl+S` / click) for compact mode.
- **Compact mode** (`--compact` flag): sidebar width shrinks to ~8 chars, hides details, topbar shows “❯”. Main area expands.

### 2.2 Top bar (unchanged footprint)
- Keep existing `#topbar` markup with `[$primary]…[$error]` variables.
- Add **model/provider badge** next to app name.
- Add **loop indicator** (when work‑loop is on).

### 2.3 Conversation area (`VerticalScroll#conversation`)
- Each turn is a `Turn` widget (existing) – keep its `id`/`classes` unchanged.
- **Auto‑scroll logic** (see §3).
- **User messages** styled `[$loop-user]`; **assistant/tool messages** styled `[$loop-tool]` / `[$loop-dim]`.
- **Markdown streaming** via `MarkdownStream` (existing) – keep body class `markdown` and markup=True.

### 2.4 Composer area (improved)
- **`Composer#composer`** (subclass of `TextArea`) remains the central text input.
- **Rounded/squircle surface**: apply `border: round $foreground` (or `$loop-dim`) to the composer container; use padding and background `$background`.
- **Placeholder/hint**: improved string showing `Shift+Enter newline, Enter send`, maybe a faint `$text-muted` style.
- **Focus highlight**: `:#composer-box:focus-within` in CSS gives a bright `$primary` outline.
- **Multiline**: Shift+Enter inserts newline, Enter sends (keep existing behavior).
- **Chip row (optional)**: above the input area display current model/agent chip using `[$loop-user]`/`[$loop-dim]`.
- **Component classes** (verified):
  - `text-area--cursor`, `text-area--placeholder`, `text-area--selection`
  - `input--cursor`, `input--placeholder`, `input--selection`
  - Use these in custom CSS to restyle cursor, placeholder, selection colors to match monochrome theme.

### 2.5 Status bar (`Static#statusbar`)
- Left‑aligned: **loop on/off**, **theme toggle** (dark/light), **compact mode** toggle.
- Right‑aligned: **token usage** (if available), **model name**, **MCP count**.
- Use theme variables `[$loop-dim]`/`[$loop-faint]` for background, `[$foreground]` for text.

---

## 3. Auto‑Scroll & User‑Scroll Respect
| Goal | Implementation |
|------|----------------|
| **Follow streaming output** when viewport is at bottom | In `_generate` streaming loop, after each token/turn append, check `self._at_bottom()`. If true, call `self.call_after_refresh(self._scroll_to_end)` (existing pattern). |
| **Release when user scrolls up** | Track `_at_bottom` flag. When user manually scrolls up, set `_at_bottom = False`. On next submit (or theme toggle), re‑anchor to bottom via `_scroll_to_end`. |
| **“Jump to latest” affordance** | Add a small “↓” indicator at the bottom‑right when user has scrolled up. On press (or `End`/`PageDown`), auto‑scroll to bottom and clear the indicator. |
| **Anchor API** | `VerticalScroll` supports `anchor()` and `_anchored`/`_anchor_released`. Use `self.conversation.anchor()` on submit if user was at bottom; otherwise do not anchor, letting the viewport lag naturally. |
| **Preserve existing helpers** | Keep `_at_bottom()`, `_scroll_to_end()`, `_add()` signatures unchanged. They already handle the “sticks if at bottom” logic. |
| **Test impact** | Headless tests that `_scroll()` and `_add()` will continue to work; add a new test `test_auto_scroll_follows_streaming_and_respects_user_scroll` in `test_cli_app.py`. |

### 3.1 Detailed auto‑scroll algorithm (pseudocode)
```python
def _on_token(self, token: str):
    # existing token handling
    self._add_turn_if_needed()
    # after turn is updated:
    was_at_bottom = self._at_bottom()
    # ... markup rendering ...
    if was_at_bottom:
        self.call_after_refresh(self._scroll_to_end)
```

Add a helper `_maybe_anchor()` called on every submit/clear that sets `self.conversation.auto_scroll = was_at_bottom` (if Textual provides such property) or manually manage the anchor state.

---

## 4. Composer / Text Box Enhancements
| Feature | Details |
|---------|---------|
| **Rounded surface** | `border: round $loop-dim` on the `Vertical#composer-area` container; inside, `Composer` has `border: round $foreground` with padding. |
| **Placeholder** | `"Shift+Enter to newline • Enter to send"` in `$text-muted`. |
| **Cursor/selection colors** | Customize `text-area--cursor` and `text-area--selection` via theme variables `$primary`/`$loop-user`. |
| **Model/agent chip row** (optional) | Small `Horizontal` above input showing `[$loop-user]GPT‑4o[/]` and `[$loop-tool]` icons when an agent run is active. |
| **Contrast** | Ensure WCAG AA: `$foreground` (#c5c5c5) on `$background` (#0a0a0a) for dark, `#0a0a0a` on `#ffffff` for light. |
| **Hint bar** (`HintBar` widget) | Keep existing; restyle with `$loop-faint` background, `$primary` text. |
| **Attachments** | File‑drop area or `st.file` button; when dropped, show thumbnail inline and add metadata path to the message. Persisted as `attachment_meta` (path only). |
| **History / New session** | Dropdown in composer right‑hand: “New session”, “Load session”, “Recent sessions”. On `Ctrl+N` new session, `Ctrl+O` load. |
| **Theme toggle** | `Ctrl+T` cycles `dark ↔ light`, updates `app.theme` and re‑applies CSS variables. |
| **Minimalist aesthetic** | No heavy borders, no noisy gradients. Use only `border: round`, surface colors, and subtle shadows (if any). |

---

## 5. Slash Palette & Commands
| Command | Function |
|---------|----------|
| `/model` | Opens `ModelPicker` modal (↑/↓ navigation, search filter, exact model name selects, unknown name becomes custom id). |
| `/provider` | Opens provider list / manager (add custom OpenAI‑compatible, set base URL + key). |
| `/connectors` | Opens `ConnectorsModal` – list, add, remove MCP/third‑party connectors. |
| `/mcp` | Same as `/connectors` but focused on MCP servers. |
| `/agent` | Opens `AgentPicker` – select or create agent persona. |
| `/attach` | File picker for images / documents; adds attachment metadata. |
| `/run` | Execute terminal command (`!cmd` alias). Output streamed in a `ToolLine` (renamed `_paint` to avoid shadow). |
| `/scan` | Trigger workspace scanner (adds findings to sidebar). |
| `/history` | Shows recent prompts / session history modal. |
| `/new` | New chat session (clear turns, reset context). |
| `/clear` | Clear conversation, keep session. |
| `/settings` | Open settings modal – work‑loop on/off, max iterations, token limit, theme, compact mode. |
| `/help` | Help overlay with keybindings. |
| `/exit` | Quit the app (prompt “Really quit?”). |
| `/loop` | Toggle work‑loop on/off (same as status‑bar button). |
| **`!cmd`** | Executes raw shell command (same as `/run`). |
| **Ctrl shortcuts** (unchanged but verified): |
| `Ctrl+N` | New session. |
| `Ctrl+C` | Three‑state: busy → stop generation; composer text → clear; otherwise arm quit (double‑tap within 2 s). |
| `Ctrl+L` | Clear conversation. |
| `Ctrl+P` | Focus palette search. |
| `Ctrl+T` | Theme toggle. |
| `Ctrl+Q` | Quit (single tap, disarmed by any typing/submit). |
| `Up/Down` | Palette + history navigation. |
| `Tab` | Autocomplete (model/provider). |
| `Esc` | Cancel current modal / clear search. |

### 5.1 Slash command parsing ( Typer groups )
- Keep existing Typer groups in `cli/main.py`: `loop`, `tui`, `theme`, `compact`.
- `/model <id>` or `/model <provider> <model>` → `_resolve_direct_model` (updates `active_selection` and persists via `cli_state`).
- Unknown names open the picker filtered to that provider.
- `/loop` toggles work‑loop; persistence via `settings.work_loop` and `/api/settings`.

---

## 6. Provider / Model / MCP Management
| Area | Details |
|------|---------|
| **AddProvider** | Enter in API‑key field advances to model; Enter in model field saves. Uses `catalog.json` presets for base‑URL / auth / format / default model. Custom `openai_compatible` kind requires base URL + key. |
| **AddModel** | Simplified: plain provider list with `●` marker, ↑/↓ or click cycles provider, focus starts on model id, Enter saves. Key only required when provider has no key (`not has_key and not is_local and auth_method != "none"`). Every added model remembered in `Session.state["added"]` (`remember_model`) so it stays in picker. |
| **ModelPicker** | ↑/↓ while search Input focused via modal `BINDINGS`/`action_cursor_up/down`; exact typed model name wins highlight; unknown typed name becomes custom model id on active provider; option id format `"{provider_id}::{model}"`. |
| **Direct model switch** | `/model <id>` / `/model <provider> <model>` → `_resolve_direct_model` switches directly; opens picker filtered if unknown. |
| **MCP connection** | `MCPManager` modal adds/removes servers; connected count displayed in sidebar; status icons (`[$loop-dim]` offline, `[$loop-user]` online). |
| **Connectors** | `ConnectorsModal` lists configured connectors (e.g., search, file‑system). Add‑connector crash fixed: `AddConnector` uses `self.KIND_PRESET` with `(label, value)` options; `Horizontal`, `Vertical` imported. |
| **Provider persistence** | Shared `active_selection` (`backend/services/selection.py`) resolved/set; `cli_state` stores last provider/model across runs. |

---

## 7. Work Loop (LangGraph) & Agent
| Item | Status / Action |
|------|-----------------|
| **Work loop default ON** | `settings.work_loop = True`, `max_agent_iterations = 12`, `max_agent_rechecks = 3`. Persisted in `runtime_flags` and exposed via `/api/settings`. |
| **`/loop` command** | Toggles work‑loop; status bar indicator shows when active. |
| **`toggle_work_loop`** | Already implemented; test `test_work_loop_toggle_persists` passes. |
| **Agent graph** (`backend/agents/graph_agent.py`) | Plan → act → verify loop; `awaiting_approval` flag; result dict (`content`, `status`, `model`). |
| **Approval gate** | Visual `ApprovalModal`; any AI‑initiated tool call remains approval‑gated (modal + resume with `approved_actions`). |
| **Tool calls** | `ToolLine._paint` (renamed from `_render`) – crash fixed; regression `test_tool_line_renders_in_layout` passes. |
| **Re‑checking loop** | LangGraph `checkpointer` ensures every request that uses tools gets re‑checked until done (default 3 re‑checks). |
| **Engine `run(..., loop=...)`** | Integrated; feeds tokens to `_generate` via `on_token` / `on_tool_event`. |

---

## 8. Bug Fixes (already identified, must remain working)
| Bug | Fix | Test |
|-----|-----|------|
| **`ToolLine._render` crash** | Renamed to `_paint` (private). | `test_tool_line_renders_in_layout` |
| **Model picker arrow keys** | While search Input focused, arrows move highlight; exact typed model preferred; unknown typed name becomes custom id. | `test_model_picker_keyboard_switches_and_accepts_custom_id`, `test_slash_model_with_id_switches_directly` |
| **`AddModel` over‑engineered Select dropdown** | Removed Select; ↑/↓ or click cycles provider; Enter saves; key only when missing; model remembered in `state["added"]`. | `test_add_model_requires_key_only_when_provider_has_none` |
| **`AddProvider` key‑field advance** | Enter in API‑key field advances to model; Enter in model field saves. | existing integration tests |
| **MCP add‑connector crash** | `AddConnector.KIND_PRESET` uses `(label, value)`; `Horizontal`, `Vertical` imported. | `test_mcp_echo_server.py` |
| **LangGraph version & core** | `langgraph>=1.0`, `langchain-core>=1.9.6` in `requirements.txt` / `pyproject.toml`. | full suite 169 passed, 1 skipped |
| **Theme variables render in Static markup** | `[$var]` works inside `Static(markup=True)` – verified via probe. | existing UI tests |
| **`focus-within` on containers** | Works for `#composer-box:focus-within` styling. | CSS test |
| **`border: round $color`** | Verified working in Textual 8.2.8; no `border-radius`. | probe4.py output |

All of the above **must remain green** after any refactoring.

---

## 9. Testing & QA
| Step | Command |
|------|---------|
| **9.1 Full test suite** | `python -X utf8 -m pytest backend/tests -q` (expect ~169 passed, 1 skipped). |
| **9.2 Targeted TUI tests** | `python -X utf8 -m pytest backend/tests/test_cli_app.py backend/tests/test_cli_ui.py -q`. |
| **9.3 Headless layout tests** | Verify ids: `#sidebar`, `#topbar`, `#conversation`, `#composer`, `#statusbar` still queryable. |
| **9.4 Auto‑scroll test** | New test: `test_auto_scroll_follows_streaming_and_respects_user_scroll` (see §3). |
| **9.5 Theme regression** | Verify `app.theme == "loop-dark"` / `"loop-light"` still works; `theme.register(app)` called. |
| **9.6 Ctrl+C three‑state** | Ensure `Ctrl+C` behaves: busy → stop; composer clear; otherwise quit after double‑tap. |
| **9.7 Work‑loop persistence** | `test_work_loop_toggle_persists`. |
| **9.8 Compile check** | `python -X utf8 -m compileall -q backend cli` (clean). |
| **9.9 Windows‑compatible path tests** | Use `svc.authorize_dir(str(tmp_path))` for shell/workspace tests; never mutate real workspace files. |

---

## 10. Documentation & README
| Item | Action |
|------|--------|
| **10.1 UI redesign notes** | Add section “Premium minimalist white/black theme, squircle panels, auto‑scroll, sidebar details”. |
| **10.2 Keybindings** | List all `Ctrl+`, `Cmd+`, and slash commands with descriptions. |
| **10.3 Model / Provider switching** | Explain `/model`, `/provider`, ModelPicker behavior, catalog presets. |
| **10.4 Work loop** | Explain `/loop`, `settings.work_loop`, `max_agent_iterations`. |
| **10.5 Auto‑scroll** | Describe how user‑scroll-up releases auto‑follow, “↓ jump to latest”. |
| **10.6 Installation / Windows** | PowerShell 5.1 compatibility notes, `loop tui --theme dark --compact`. |
| **10.7 Troubleshooting** | Common failures (theme vars, focus‑within, `border: round`). |
| **10.8 Changelog** | Add “v0.5‑premium‑ui” entry summarizing all new/changed features. |

---

## 11. Migration / Roll-out Plan
| Phase | Milestone | Target |
|-------|-----------|--------|
| **M1** | Rewrite `cli/ui/theme.py` monochrome + squircle variables. | 1 week |
| **M2** | Add `Horizontal` root + `#sidebar` to `LoopApp.compose`; implement `_refresh_chrome()` sidebar population. | 1 week |
| **M3** | Auto‑scroll logic + user‑scroll respect; “↓ jump to latest” affordance. | 5 days |
| **M4** | Restyle composer, placeholder, cursor, selection via theme classes. | 5 days |
| **M5** | Implement slash palette updates (`/model`, `/provider`, `/connectors`, `/mcp`, `/agent`, `/attach`, `/run`, etc.) with picker fixes. | 1 week |
| **M6** | Fix remaining bugs (ToolLine `_paint`, AddModel key gate, AddProvider advance). | 3 days |
| **M7** | Run full test suite; fix any regressions. | 3 days |
| **M8** | Update README, add keybinding tables, theme notes. | 2 days |
| **M9** | Beta release – `loop tui --theme dark --compact`; verify Windows PowerShell 5.1/PS7/Windows Terminal. | 1 week |
| **M10** | Final polish; incorporate user feedback; publish v1.0. | Ongoing |

---

## 12. Success Criteria (what “done” looks like)
- **UI** is minimalist white/black with squircle‑rounded panels (`border: round`) throughout (sidebar, composer, modals, topbar, status bar).
- **Auto‑scroll** follows streaming output when at bottom, releases on user scroll-up, and provides “↓ jump to latest”.
- **Sidebar** shows provider/model, context window/usage, MCP count + names, connectors, work‑loop status, agent status, prompt‑history count + last prompt, workspace dir, tools count, recent tool activity.
- **All existing ids/helpers** (`_scroll`, `_add`, `_turns`, `_palette_mode`, `#palette`, `_topbar_text`, `_pick_model`, `app.theme`, `_busy`, `_workspace_authed`) remain functional; headless tests pass unchanged.
- **Slash commands** `/model`, `/provider`, `/connectors`, `/mcp`, `/agent`, `/attach`, `/run`, `/scan`, `/history`, `/new`, `/clear`, `/settings`, `/help`, `/exit`, `/loop` all work; `!cmd` executes commands.
- **Model/provider switching** persists via `active_selection` / `cli_state`; picker navigation with ↑/↓ works while search is focused; exact model name selects; unknown name becomes custom id.
- **Work loop** defaults ON, toggleable via `/loop` or status‑bar button; persistence across sessions.
- **Ctrl‑C** three‑state behavior works; `Ctrl+N` new session; `Ctrl+L` clear; `Ctrl+T` theme toggle; `Ctrl+Q` quit after double‑tap.
- **Full test suite**: 169 passed, 1 skipped, compile clean.
- **Windows compatibility**: `loop tui --theme dark --compact` launches in PowerShell 5.1/PS7/Windows Terminal without errors.

---

## 13. Next Immediate Action
1. **Create a branch** (or working copy) for the UI redesign.
2. **Execute step M1**: rewrite `cli/ui/theme.py` with monochrome palettes and squircle `border: round` variables.
3. **Commit** and run the existing test suite to confirm no regressions.
4. **Proceed to M2** – add sidebar layout and `_refresh_chrome()` updates.
5. **Iterate** through the remaining milestones, pausing for test‑suite validation after each major change.

*End of Plan.*