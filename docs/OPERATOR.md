# LOOP Operator — advanced computer agent

This page describes the operator features added on top of the existing
computer-use runtime. Every feature below uses the same service container,
agent engine, provider manager, Playwright adapter, workflow runner, approval
gates and audit log as the rest of LOOP. There is no second orchestration
system and no mock success path.

## What is implemented

| Area | Backend | CLI | API | GUI |
|------|---------|-----|-----|-----|
| Self-healing browser runs | yes | `/computer run`, `/record replay` | `POST /api/operator/...` | via Operator → Recorder replay |
| Workflow recorder + replay | yes | `/record …` | `/api/operator/recordings…` | Operator → Recorder |
| Persistent computer context and profiles | yes | `/computer profiles`, `/computer applications`, `/computer inspect` | `/api/operator/context`, `/profiles` | Operator → Profiles |
| Editable task planner | yes | `/plan …` | `/api/operator/plans…` | API/CLI only |
| Multi-agent collaboration | yes | `/team …`, `/agents team` | `/api/operator/team/run` | API/CLI only |
| Task timeline and reports | yes | `/tasks`, `/reports` | `/api/operator/tasks…` | Operator → Tasks |
| Macros | yes | `/macro …` | `/api/operator/macros…` | Operator → Macros (run) |
| Browser intelligence | yes | via API | `/api/operator/browser/…` | API/CLI only |
| File/project review | yes | via API | `/api/operator/files/…` | API/CLI only |
| Controlled file transfer | yes | via API | `/api/operator/transfers…` | API/CLI only |
| Notification centre | yes (in-app) | `/notifications` | `/api/operator/notifications` | Operator → Notifications |
| Node workflow builder | yes | `/workflow create` (JSON) | `/api/operator/builder/…` | API/CLI only |

The GUI has one new **Operator** page (`/operator`) with tabs for tasks and
timeline, recorder, workflows and runs, profiles and preferences, macros and
notifications. Planner and team, browser audits, file review, transfers and the
node builder use the API/CLI in this pass.

## Self-healing automation

`backend/operator/healing.py` runs real Playwright actions and:

- retries a failed click/type with a different locator strategy
  (`#id` → `[name]` → `[aria-label]` → `[data-testid]` → semantic DOM match);
- inspects the live DOM and refuses an ambiguous match instead of clicking the
  wrong element;
- handles navigation failure by retrying the canonical URL;
- reports unexpected dialogs and dismisses them without accepting prompts;
- verifies each recovered action (URL change, DOM change, typed value);
- writes a checkpoint after each step so a failed task can resume;
- records every retry and recovery in the task timeline and audit log.

It does not repeat the same failing selector, and it never reports success for
an action it did not verify.

## Workflow recorder and replay

`backend/operator/recorder.py`

- Start, pause, resume and stop a recording.
- Events come from the API/GUI (click, type, navigate, press, scroll, wait,
  screenshot) or from a Playwright page LOOP controls (`install_capture`,
  `drain_capture`).
- Secret fields (password, token, OTP, card, CVV, SSN, security code) are
  stored as `[redacted]`; replay refuses to type them.
- Save compiles the recording into a normal workflow: one `approval` step and
  one `browser` step. Replay uses the self-healing executor.
- Generate a Playwright/Python script and a natural-language instruction.

## Computer context and profiles

`backend/operator/context.py` — saved in the settings table and
`operator_profiles`:

- approved apps, folders, URLs, browser, workspace, projects, patterns, notes;
- development / research / testing / custom profiles;
- activate a profile loads it into context but opens nothing automatically;
- project resolution returns a candidate only when it is unambiguous;
- search and delete are explicit; credential-like text is rejected.

## Planner, tasks and reports

`backend/operator/planner.py` builds a deterministic plan: objective,
environment, apps, files, URLs, tools, dependencies, risks, approvals, expected
output and editable steps. Approve all, approve selected steps, skip a step or
add your own instruction. Long tasks get checkpoints and a real timeline:
`PENDING → PLANNING → WAITING_FOR_APPROVAL → RUNNING → VERIFYING → COMPLETED`
plus `PAUSED`, `FAILED`, `CANCELLED`. Progress is the real step index, not a
made-up percentage.

## Multi-agent team

`backend/operator/team.py` uses the existing agent profiles (assistant, coding,
browser, research, security) and the existing engine. It calls only the roles a
request needs, caches duplicate role+prompt calls, shares the plan and results,
writes every delegation to the task log and ends with verification and a real
report. If the provider is missing, the failure is recorded; nothing is faked.

## Macros

`backend/operator/macros.py` — validated JSON, not generated Python. Steps:
`browser`, `open`, `wait`, `condition`, `loop` (max 100), `approval`, `notify`,
`output`. Variables use `${name}`. Runs create a task, respect stop/pause, and
browser steps use the self-healing executor.

## Browser intelligence

`BrowserIntelligence` supports named sessions with multiple tabs, page audits
(console errors, failed requests, broken images, link checks, forms,
accessibility facts, load time, screenshot) and screenshot comparison with
Pillow. Every URL must be in the existing allowlist. CAPTCHAs, paywalls and
auth protections are never bypassed.

## File review and transfers

`FileReviewService.review()` is read-only: duplicates, large files, categories,
metadata and project-config checks. It produces a report and deletes nothing.
Rename is separate, approved and reversible.
`SharingService` proposes a transfer, checks the authorized roots and the size
limit (`LOOP_OPERATOR_TRANSFER_MAX_MB`, default 25), and copies only after
approval, with a SHA-256 check and an audit record.

## Notifications

In-app notifications are stored and shown by CLI/API. External delivery is not
configured; LOOP will not send an external notification without a user-authorized
connector action.

## Security rules

- Pages, documents, screenshots and downloads are untrusted data.
- Page content cannot change tool permissions or the user's instructions.
- Password/secret values are never recorded or stored in context.
- Irreversible actions need explicit approval.
- The full filesystem is never exposed to a remote/shared environment.
- Emergency stop disables computer use immediately.

## CLI

```
/record start <name>      /record pause | resume | stop
/record save <name>       /record list | show <id> | replay <id> --approve
/record script <id>       /record instruction <id>
/record add <type> <target> [:: value]

/workflows               /workflow run <id> --approve | show | create <json> | delete
/macro list | run <name> --approve k=v | create <json> | show | delete
/computer profiles list|create <name> [:: kind]|use <id>|show <id>|delete <id>
/computer applications   /computer inspect
/plan <objective>        /plan approve <task-id>  /plan show <task-id>
/team <objective>        /agents team
/tasks                   /tasks pause|resume|stop <id> | /tasks report <id>
/reports [show <task-id>]
/notifications [list|unread|read|clear]
/permissions
```

## Configuration

| Variable | Default | Purpose |
|----------|---------|---------|
| `LOOP_OPERATOR_TRANSFER_MAX_MB` | `25` | Maximum file size for an approved transfer |

Computer-use still needs `/computer on <domain>` (or the GUI Local computer
card). The allowlist is shared by browser runs and browser audits.

## Testing

`backend/tests/test_operator.py`, `test_operator_api.py` and
`test_operator_cli.py` cover context, profiles, tasks, recorder redaction and
save, macro limits and runs, planner edits, builder validation, file review,
rename/transfer approvals, notifications, team coordination, locator
alternatives, the API and the slash commands.

## Honest limitations

- Screen vision (understanding arbitrary pixels with a model) is not added.
- Desktop click/type is still not implemented; only approved app/URL opening,
  screenshots and window listing.
- The GUI Operator page covers tasks, recorder, workflows, profiles, macros and
  notifications. Planner/team, browser audits, file review, transfers and the
  node builder still use the API/CLI.
- Remote desktop sessions and remote file transfer over the network are not
  added; transfers are approved local copies between authorized folders.
- Captchas, paywalls and authentication protections are never bypassed.
