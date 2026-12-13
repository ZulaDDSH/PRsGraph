# Consolidation audit (2026-12-05)

Where the dashboard has more surfaces than it needs, measured from the code, with a phased plan. No behaviour changes here; each phase is its own PR.

## What exists

| Layer | Today |
| --- | --- |
| Nav buttons | 14 in `app/frontend/views/navigation.html` — Queue, History, Requirements, Goals, Code graphs, Learning, Logs, Chat, Docs, Mission, Changelog, Flow, Settings, Usage |
| Page routes | 13 in `app/frontend/scripts/routes.js` (`settings`, `learning`, `logs`, `ready`, `chat`, `docs`, `goals`, `codegraphs`, `changelog`, `mission`, plus `run`, `review`, `doc`) |
| Frontend code | 30 scripts, 13,726 lines; 19 stylesheets |
| Backend | 65,228 lines of Python; `app/pr_review.py` alone is 3,532 |
| Assembly | `app/page.html` includes every script unconditionally — nothing is lazily loaded |

## Duplication that is real

### 1. Director Office is a tab inside Chat, not a surface of its own

- `paintDirectorOffice()` occupies `app/frontend/scripts/chat.js:568-989` — **422 lines of a 2,790-line file** — and is dispatched from `paintChat` at `chat.js:2507` (`CH.view === "director"`).
- It owns its own state (`CH.directorDm`, `CH.directorRules`, `CH.shiftReport`) and six API helpers (`apiDirectorDmRead/Post`, `apiDirectorRulesLoad/Action`, `apiShiftReportLoad/Save`, plus `apiChatSecurity`), and it drives chat's refresh loop from three places (`chat.js:754`, `:877`, `:2680`).
- It only appears for directors, so most of the time Chat carries four tabs of chat work and one hidden admin pane.

### 2. Mission Control and Director Office are two halves of the same job

Mission Control (`app/frontend/scripts/mission-control.js`, 618 lines, fed by `app/features_api.py:get_mission`) is Activity Feed, Trash, Collision Radar and Standup Digest. Director Office is security (ban/unban, channel lockdown), the private DM room, director rules, and a **shift report**.

The overlap is not stylistic:

- **Two reporting surfaces**: the shift report in Director Office and the Standup/Handoff Digest in Mission Control both summarise recent activity for handoff.
- **Two moderation views**: bans and lockdowns live in Director Office, while the audit trail of those same actions — every `record_audit(..., refused=True)` — is in Mission Control's Activity Feed.
- Both write to the same store: `mission_control.record_audit` is called by the chat security endpoints and by the mission endpoints.

Splitting "what happened" (Mission) from "what I can do about it" (Director Office) is the split worth removing.

### 3. Two nav buttons, one component

`#docs` and `#chat` both open `chat.js` (`openDocs` at `chat.js:2704`, `openChat` at `:2757`) because the Docs Vault is a `CH.view`. That is defensible — Docs is a destination people link — but it means the "Docs" button is a deep link, not a page, and any merge of surfaces has to keep `#docs` and `#doc/<id>` working.

### 4. Six files for one feature

Code Graphs are spread across `codegraph.js` (2,334), `codegraph-page.js` (235), `codegraph-insights.js` (362), `codegraph-whatif.js` (451), `graph-view.js` (413), `graph-layout.js` (392) plus five stylesheets — 4,187 JS lines. Cohesive, but the page, the insights and the what-if simulator are all views of the same data with their own mount points.

### 5. Backend route handling is split three ways

`pr_review.py` holds the dashboard handler, the MCP HTTP entry, the review pipeline and 40+ route bodies; `features_api.py` (701) holds mission, graphs, goals projections and changelog; `chat.py` (1,506) holds chat, tasks, docs, memory and director rooms. There is no single route table that says who owns what beyond the `GET_ROUTES`/`POST_ROUTES` dicts.

## Phased plan

Each phase is one PR, no behaviour change unless stated, and each is reviewable on its own.

| # | Change | Risk | How it is verified |
| --- | --- | --- | --- |
| 1 | **Merge Director Office into Mission Control** as a Director tab: move `paintDirectorOffice` and its six helpers into `frontend/scripts/director-office.js`, register it as an `MC_TABS` entry shown to directors, drop the `director` tab from `paintChat`, keep the endpoints unchanged | Medium — 422 lines move, and the pane depends on `CH` state and chat's refresh loop | The page must be opened as a director (see "What this audit could not do") |
| 2 | **Retire the duplicate reporting surface**: the shift report and the Standup Digest should share one generator, with one control in Mission Control | Low — one endpoint feeding two views becomes one | Unit test on the shared generator |
| 3 | **Group the nav**: three groups (Review: Queue, History, Requirements; Ops: Mission, Logs, Flow; Knowledge: Goals, Code graphs, Learning, Docs, Changelog) with Settings and Usage in the header. Marketing text and screenshots follow the same grouping (`features_api.py` already groups pages as docs_chat, mission, learning_admin) | Low — markup and CSS | `test_page_render.py` plus a visual pass |
| 4 | **Fold the Code Graph views** into one module with three mount points, keeping the same URLs | Medium | Existing codegraph tests |
| 5 | **Extract route bodies** out of `pr_review.py` into `routes/` modules behind the existing tables | High — touches the review pipeline's host module | Full suite; do last, if at all |

Phases 1 and 2 are the ones the request names; 3 makes the result visible; 4 and 5 are cleanup that pays off only after the first three.

## What this audit could not do

Phase 1 moves 422 lines of DOM-building code across files and rewires a refresh loop. That cannot be checked by reading: it needs the dashboard running, signed in as a director, with the Director tab opened, a DM sent, the rules panel saved, and the chat tab confirmed gone. Standing instruction for this work is "no build on this machine", so the move was **not** attempted blind — a broken Director Office is worse than a duplicated one.

To do it safely: run the server locally once, open `#mission` with `DIRECTOR_IPS` set (or a director-mode dashboard user), and check the four panes before and after the move. If running it here is acceptable, phase 1 is a single PR.

## What is not duplicated

- `demo-data.js` and `demo-progress.js` are included unconditionally but back the demo mode; they are dead weight in production, not dead code. Removing them means moving demo fixtures behind a flag — cheap, but a separate change.
- Nothing in `frontend/scripts` is loaded but unreferenced, and no page in `routes.js` lacks a nav entry except `run`, `review` and `doc`, which are deep links by design.
