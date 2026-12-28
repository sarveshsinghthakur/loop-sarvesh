"""LOOP terminal design system: Textual themes + stylesheet.

Minimalist monochrome ("white & black") design. Every colour is driven by
Textual CSS variables so the UI stays grayscale in both themes and widgets
never hardcode a palette. Textual has no ``border-radius`` property, so the
"squircle" look is achieved with ``border: round`` panels, generous padding
and neutral surface tones (never boxy ``solid`` borders).
"""
from __future__ import annotations

from textual.theme import Theme

try:
    from backend.core.config import APP_VERSION as VERSION
except Exception:  # noqa: BLE001
    VERSION = "1.0.3"

DARK = Theme(
    name="loop-dark",
    primary="#ffffff",
    secondary="#d4d4d4",
    accent="#ffffff",
    foreground="#ededed",
    background="#0a0a0a",
    surface="#141414",
    panel="#101010",
    success="#d4d4d4",
    warning="#bdbdbd",
    error="#ffffff",
    dark=True,
    variables={
        "loop-dim": "#8a8a8a",
        "loop-faint": "#5a5a5a",
        "loop-rule": "#262626",
        "loop-user": "#ffffff",
        "loop-tool": "#bdbdbd",
        "loop-code-bg": "#121212",
        "loop-selected": "#1f1f1f",
        "loop-muted": "#737373",
        "loop-surface-2": "#1a1a1a",
    },
)

LIGHT = Theme(
    name="loop-light",
    primary="#0a0a0a",
    secondary="#404040",
    accent="#0a0a0a",
    foreground="#0a0a0a",
    background="#ffffff",
    surface="#fafafa",
    panel="#f5f5f5",
    success="#404040",
    warning="#525252",
    error="#0a0a0a",
    dark=False,
    variables={
        "loop-dim": "#737373",
        "loop-faint": "#a3a3a3",
        "loop-rule": "#e5e5e5",
        "loop-user": "#0a0a0a",
        "loop-tool": "#525252",
        "loop-code-bg": "#f5f5f5",
        "loop-selected": "#ececec",
        "loop-muted": "#8a8a8a",
        "loop-surface-2": "#efefef",
    },
)

THEMES = {"dark": DARK, "light": LIGHT}


CSS = """
Screen {
    background: $background;
    color: $foreground;
    layout: vertical;
}

/* ── root split: left nav + main column + right status ──────────────── */
#root {
    height: 1fr;
    width: 1fr;
}

#main {
    width: 1fr;
    height: 1fr;
}

#sidebar {
    width: 28;
    height: 1fr;
    margin: 1 0 1 1;
    padding: 0 1;
    background: $panel;
    border: round $loop-rule;
    scrollbar-size-vertical: 1;
    scrollbar-background: $panel;
    scrollbar-color: $loop-rule;
    scrollbar-color-hover: $loop-faint;
    scrollbar-color-active: $primary;
}

#sidebar.hidden {
    display: none;
}

#sidebar-body {
    height: auto;
    background: transparent;
    padding: 1 0;
    color: $foreground;
}

#sidebar-body .side-title {
    color: $primary;
    text-style: bold;
}

#sidebar-body .side-dim {
    color: $loop-dim;
}

#right-sidebar {
    width: 30;
    height: 1fr;
    margin: 1 1 1 0;
    padding: 0 1;
    background: $panel;
    border: round $loop-rule;
    scrollbar-size-vertical: 1;
    scrollbar-background: $panel;
    scrollbar-color: $loop-rule;
    scrollbar-color-hover: $loop-faint;
    scrollbar-color-active: $primary;
}

#right-sidebar.hidden {
    display: none;
}

#right-sidebar-body {
    height: auto;
    background: transparent;
    padding: 1 0;
    color: $foreground;
}

/* ── header ─────────────────────────────────────────────────────────── */
#topbar {
    height: 1;
    padding: 0 2;
    background: $background;
    color: $loop-dim;
}

/* ── welcome hero ───────────────────────────────────────────────────── */
#hero-wrap {
    height: auto;
    padding: 1 2 0 2;
    background: $background;
}

#hero {
    height: auto;
    padding: 0 0 1 0;
}

#hero-actions {
    height: 3;
    margin: 0 0 1 0;
}

.chip {
    width: auto;
    height: 3;
    border: round $loop-rule;
    background: $surface;
    color: $foreground;
    padding: 0 1;
    margin: 0 1 0 0;
}

.chip:hover {
    border: round $primary;
    background: $loop-selected;
}
#topbar .brand {
    color: $primary;
    text-style: bold;
}
#topbar .sep {
    color: $loop-faint;
}
#topbar .meta {
    color: $loop-dim;
}
#topbar .right {
    width: auto;
    color: $loop-faint;
    text-align: right;
}
#topbar-right {
    width: auto;
    color: $loop-faint;
}

/* ── conversation ───────────────────────────────────────────────────── */
#conversation {
    height: 1fr;
    padding: 0 2;
    scrollbar-size-vertical: 1;
    scrollbar-background: $background;
    scrollbar-color: $loop-rule;
    scrollbar-color-hover: $loop-faint;
    scrollbar-color-active: $primary;
}

.turn {
    height: auto;
    margin: 1 0 0 0;
    padding: 0 0 0 1;
    border-left: outer $loop-rule;
}

.turn.user {
    border-left: outer $loop-user;
}

.turn.assistant {
    border-left: outer $primary;
}

.turn.system {
    border-left: outer $loop-faint;
}

.turn.error {
    border-left: outer $error;
}

.turn-head {
    height: 1;
    color: $loop-dim;
    layout: horizontal;
}
.turn-head .who {
    width: auto;
    height: 1;
    text-style: bold;
    color: $primary;
}
.turn-head .when {
    width: auto;
    height: 1;
    margin: 0 0 0 1;
    color: $loop-faint;
}
.turn.user .turn-head .who {
    color: $loop-user;
}
.turn.error .turn-head .who {
    color: $error;
}
.turn.system .turn-head .who {
    color: $loop-dim;
}
.turn.assistant .turn-head .who {
    color: $primary;
}

/* The Markdown widget itself carries the .turn-body class, so every
   MarkdownBlock subclass below is a direct descendant of .turn-body. */
.turn-body {
    height: auto;
    padding: 0 0 0 0;
    margin: 0;
    background: transparent;
    color: $foreground;
}

.turn-body MarkdownBlock {
    margin: 0;
}

.turn-body MarkdownH1,
.turn-body MarkdownH2,
.turn-body MarkdownH3 {
    margin: 0 0 1 0;
    text-style: bold;
    color: $primary;
}

.turn-body MarkdownH4,
.turn-body MarkdownH5,
.turn-body MarkdownH6 {
    margin: 0 0 1 0;
    text-style: bold;
    color: $foreground;
}

.turn-body MarkdownParagraph {
    margin: 0 0 1 0;
}

.turn-body MarkdownBulletList,
.turn-body MarkdownOrderedList {
    margin: 0 0 1 1;
}

.turn-body MarkdownBullet {
    color: $loop-dim;
}

.turn-body MarkdownFence {
    background: $loop-code-bg;
    margin: 1 0;
    padding: 0 1;
    border: round $loop-rule;
    color: $foreground;
}

.turn-body MarkdownFence > Label {
    padding: 1 1;
}

.turn-body MarkdownBlockQuote {
    border-left: outer $loop-rule;
    padding-left: 1;
    color: $loop-dim;
}

.turn-body MarkdownTable {
    margin: 1 0;
}

.turn-body MarkdownHorizontalRule {
    color: $loop-rule;
}

/* ── tool activity ──────────────────────────────────────────────────── */
.tool {
    height: auto;
    margin: 0 0 0 1;
    padding: 0 0 0 1;
    border-left: outer $loop-faint;
    color: $loop-dim;
}
.tool .tool-name {
    color: $loop-tool;
    text-style: bold;
}
.tool.done {
    border-left: outer $success;
}
.tool.failed {
    border-left: outer $error;
}
.tool.running .tool-name {
    color: $warning;
}

.notice {
    height: auto;
    margin: 0 0 0 1;
    padding: 0 0 0 1;
    border-left: outer $loop-rule;
}

/* ── composer ───────────────────────────────────────────────────────── */
#composer-area {
    height: auto;
    padding: 0 2;
    background: $background;
}

#composer-chip {
    height: 1;
    color: $loop-faint;
    padding: 0 1;
}

#composer-box {
    height: auto;
    min-height: 3;
    max-height: 12;
    border: round $loop-faint;
    background: $surface;
    padding: 0 1;
}

#composer-box:focus-within {
    border: round $primary;
}

#composer-box.busy {
    border: round $warning;
}

#composer-box.busy:focus-within {
    border: round $warning;
}

#composer {
    height: auto;
    min-height: 1;
    max-height: 10;
    background: $surface;
    border: none;
    padding: 0;
    color: $foreground;
}

#composer:focus {
    border: none;
}

#composer > .text-area--placeholder {
    color: $loop-faint;
    text-style: italic;
}

#composer > .text-area--cursor {
    color: $background;
    background: $primary;
}

#composer > .text-area--cursor-line {
    background: $surface;
}

#composer > .text-area--selection {
    background: $loop-selected;
    color: $foreground;
}

#composer > .text-area--suggestion {
    color: $loop-dim;
}

#composer-hint {
    height: 1;
    color: $loop-faint;
    padding: 0 1;
}

#composer-hint .key {
    color: $loop-dim;
}

#composer-hint .busy {
    color: $warning;
}

#jump-latest {
    height: 1;
    color: $primary;
    text-style: bold;
    text-align: right;
    padding: 0 1;
    background: $background;
}
#jump-latest:hover {
    background: $loop-selected;
}

/* ── slash palette ──────────────────────────────────────────────────── */
#palette {
    height: auto;
    max-height: 12;
    margin: 0 0 1 0;
    background: $panel;
    border: round $loop-rule;
    padding: 0 1;
    scrollbar-size-vertical: 1;
}

#palette:focus {
    border: round $loop-rule;
}

#palette > .option-list--option {
    padding: 0 1;
    color: $foreground;
}

#palette > .option-list--option-highlighted {
    background: $loop-selected;
    color: $primary;
}

#palette > .option-list--option-disabled {
    color: $loop-faint;
}

/* ── status bar ─────────────────────────────────────────────────────── */
#statusbar {
    height: 1;
    padding: 0 1;
    background: $background;
    color: $loop-faint;
}
#statusbar .dot {
    color: $success;
}
#statusbar .dot.bad {
    color: $error;
}
#statusbar .dot.warn {
    color: $warning;
}
#statusbar .label {
    color: $loop-dim;
}
#statusbar .sep {
    color: $loop-rule;
}

/* ── modals ─────────────────────────────────────────────────────────── */
ModalScreen {
    align: center middle;
    background: $background 60%;
}

#modal {
    width: 84;
    max-width: 96%;
    height: auto;
    max-height: 90%;
    background: $panel;
    border: round $loop-rule;
    padding: 1 2;
    overflow: hidden;
}

#modal.wide {
    width: 100;
}

#modal-title {
    height: auto;
    color: $primary;
    text-style: bold;
    padding: 0 0 1 0;
}

#modal-sub {
    height: auto;
    color: $loop-dim;
    padding: 0 0 1 0;
}

#modal-body {
    height: 1fr;
    max-height: 24;
    min-height: 0;
    scrollbar-size-vertical: 1;
}

#modal-body OptionList {
    height: auto;
    max-height: 22;
    background: $surface;
    border: round $loop-rule;
    padding: 0 1;
}

#modal-body OptionList > .option-list--option {
    padding: 0 1;
}

#modal-body OptionList > .option-list--option-highlighted {
    background: $loop-selected;
    color: $primary;
}

#modal-actions {
    height: auto;
    padding: 1 0 0 0;
    align-horizontal: right;
}

#modal-actions Button {
    margin-left: 1;
    min-width: 12;
    height: 3;
    border: round $loop-rule;
    background: $surface;
    color: $foreground;
}

#modal-actions Button.primary {
    background: $primary;
    color: $background;
    border: round $primary;
    text-style: bold;
}

#modal-actions Button.danger {
    background: $error;
    color: $background;
    border: round $error;
}

#modal-actions Button:hover {
    background: $loop-selected;
}

#modal-actions Button.primary:hover {
    background: $primary;
}

.field {
    height: auto;
    padding: 0 0 1 0;
}

.field .label {
    height: 1;
    color: $loop-dim;
}

.field Input {
    border: round $loop-rule;
    background: $surface;
    padding: 0 1;
    height: 3;
}

.field Input:focus {
    border: round $primary;
}

.field Select {
    border: none;
    background: $surface;
}

.field Select > SelectCurrent {
    border: round $loop-rule;
    background: $surface;
    height: 3;
}

.field Select:focus > SelectCurrent {
    border: round $primary;
}

#modal-hint {
    height: auto;
    color: $loop-faint;
    padding: 1 0 0 0;
}

.kv {
    height: auto;
    color: $foreground;
}

.kv .k {
    color: $loop-dim;
}

#confirm-body {
    height: auto;
    padding: 0 0 1 0;
}

/* ── compact mode ───────────────────────────────────────────────────── */
Screen.compact #sidebar {
    width: 10;
    padding: 0;
    border: round $loop-rule;
}
Screen.compact #right-sidebar {
    display: none;
}
Screen.compact #hero-wrap {
    display: none;
}
Screen.compact #topbar {
    padding: 0 1;
}
Screen.compact #sidebar-body {
    padding: 1 0;
    text-align: center;
}
Screen.compact #conversation {
    padding: 0 1;
}
Screen.compact .turn {
    margin: 0;
}
Screen.compact #composer-box {
    min-height: 1;
}
Screen.compact #composer-hint {
    display: none;
}
Screen.compact #composer-chip {
    display: none;
}

/* ── misc ───────────────────────────────────────────────────────────── */
.spinner {
    height: 1;
    color: $warning;
}

Footer {
    display: none;
}

ToastRack {
    align: right top;
}
"""


def register(app) -> None:
    """Register both LOOP themes on a Textual app."""
    for theme in THEMES.values():
        app.register_theme(theme)
