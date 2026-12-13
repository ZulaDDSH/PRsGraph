# PR Review System

A small web dashboard that lists open pull requests for a set of GitHub repositories and lets your team decide when each one is
reviewed, by which model and at what depth. A review reads the diff **and the checked-out code**, is re-checked by a skeptical second
pass, and is posted back to the pull request as a comment.

Nothing runs by itself: a review starts only when someone presses a button in the dashboard.

## What it does

- Lists open PRs for the repos in `REPOS` and the ones added in **Settings > Repositories** with size, CI state, author and review state. Filter by repo, author and status.
- **Settings > Repositories** (Settings owner only): add a repository by `owner/name` or its GitHub link, or remove one added there. It applies at once for
  everyone, with no restart, and is kept in `/work/repos.json`. Before adding, the server checks that its GitHub token can see the repository and list
  its pull requests. A fine-grained token must have the repository in its repository access, with the permissions in Setup step 2, for reviews to be
  posted there. Repositories in `REPOS` show as Server config and are changed only in `.env`. Removing one stops listing and reviewing it; its reviews,
  findings and lessons are kept.
- Run a review for one PR or a selection. Pick the model (Sonnet 5.5, Opus 5.5, Haiku 5.5, or any OpenCode model you list in
  `OPENCODE_MODELS`) and depth (Quick, Standard, Thorough).
  The selectors at the top apply to every row; each row can override.
  For OpenCode models the depth is sent as the levels those models list: Quick is low, Standard is high and Thorough is max (they have no
  medium). Claude models get low, medium and high.
- When a PR checkout is available, CodeGraph can add related source from a temporary index of that exact checkout. Indexing has time and disk limits; if it cannot finish, the normal review continues. With reviewer isolation applied it runs as its own throwaway uid, which can add its index to the checkout but cannot change the checked-out files. Telemetry is disabled.
- Each repository's latest successfully indexed PR also has a visual code graph in the review drawer. Open folders and files to explore the indexed relationships; the graph shows its PR and commit, which may differ from the review currently open. CodeGraph does not currently index GDScript.
- **Live progress.** While a review runs, its Run cell shows the stage it is in, how long it has been there and what the model is doing
  (for example the file it is reading). A queued review shows its place in the queue. Clicking it opens a full-width page with every stage
  and how long it took, and the model's own output as it streams: files read, searches, thinking and text, with keys removed on the server.
  The stages are stored with the review, so the same page (the Stages link in the review panel) still works after it finishes.
- **Repo access.** The reviewer gets a shallow, read-only checkout of the PR head and can open surrounding files, callers and build
  files instead of guessing from the diff.
- **CI context.** Check and Actions results are included so it does not claim a build fails when CI passed.
- **Second check.** A skeptical pass re-opens the code behind each finding. Wrong findings are dropped, unsettled ones are marked
  `[unverified]`. Turn it off in Settings.
- **Claude checks OpenCode reviews.** When an OpenCode model reviews, the second check is done by Sonnet 5.5 (or Opus 5.5, set in
  Settings) in one cheap call: it gets only each finding's lines and the matching diff hunk, all findings batched, no tools. Wrong findings
  are removed before posting, the comment gets a "Second check by ..." section, and each review gets a score. Settings > Reviewer quality
  shows each OpenCode model's average score, how many of its findings held up, wrong findings per review, and Claude vs OpenCode tokens
  per review. An optional full audit (1 in 5/10/20 commits, off by default) re-reads the whole change to count what the OpenCode model
  missed. A per-review Claude token cap (default 50,000) keeps the check bounded. Expected use: about 5,000 to 15,000 Claude tokens per
  OpenCode review, against 100,000 or more for a full Claude review.
- **Settings page.** Uses the full width of the window, with tabs across the top, one per section (providers and keys, with status only
  and never the key; usage; reviewers; second check; reviewer quality; posting; follow-up reviews; automation; ready to merge; learning; reviewer
  notes).
  Opening Settings lands on the first section. Each section is its own page with its own address (`#settings/reviewers` and so on, so
  it can be linked and survives a reload), laid out as full-width rows: what the setting is on the left, its control on the right, with a
  thin line between rows. A Save / Discard bar stays at the bottom. The Learning page works the same way (`#learning/lessons`).
- **Usage (the Usage button beside the theme button).** How much of the server's OpenCode and Claude allowance is left, as a bar per window with the percent
  left and when it resets, and when the reading was taken. The server reads it with the keys it already holds, which never reach the page:
  OpenCode Go's rolling, weekly and monthly windows from `https://opencode.ai/zen/go/v1/usage` (override with `OPENCODE_USAGE_URL`), and the
  Claude plan's 5-hour and weekly windows from Anthropic's OAuth usage endpoint with the server's Claude sign-in. Neither endpoint is
  documented by its provider, so either may change. When the Claude plan cannot be read that way (a long-lived `claude setup-token` token
  may not be allowed to), the page shows the limits Claude Code reported on the server's last Claude runs instead and says so. Readings
  are kept for 5 minutes, and Refresh reads again at most every 30 seconds. Same approach as ZulaDDSH/deepseek-harness's quota controller.
- **Settings presets.** The first Settings tab (`#settings/presets`) sets every setting in one step: Balanced (the recommended
  start, close to a new server), Strict (Claude Opus at Thorough depth, every finding re-checked, automatic reviews, the draft gate and
  medium and high findings blocking merges), Fast and light (Quick depth, no second check, least Claude use) and Hands-off (automatic
  reviews and posting, lessons switch on by themselves, only high findings block). Each one shows a Now / After table of what it would
  change before anything is saved, and every setting stays editable on its own tab afterwards. Presets use OpenCode when the server lists
  OpenCode models, and leave alone which OpenCode model runs, committing the learning data and the local model. They never hold or show
  a key or token, and never touch reviewer notes.
- **Comments.** The finished review is posted as one PR comment. Each reviewer (model) gets its own comment, so running two models
  gives two comments; re-running a model updates only its own. Comments are labelled "reviewer A/B/C" and never name the model.
- **Code suggestions.** When a finding has a small concrete fix, the reviewer writes it as code. Fixes on lines the pull request changed are
  posted as GitHub suggested changes on those lines (red and green, with a Commit suggestion button), in one pull request review next to
  the summary comment. Fixes elsewhere are shown in the summary comment as red and green `diff` blocks. "Suggest improvements" does the same.
  Re-posting for the same commit replaces the earlier suggestions instead of adding more. Turn inline posting off in Settings to get only the
  diff blocks. The dashboard shows the suggestions under the review.
- **Follow-up reviews that re-check, not re-invent.** Each reviewer keeps a numbered list of what it found on a pull request. When new
  commits arrive, it first re-checks every earlier finding against the current code (fixed, partly fixed or still present) and only looks
  for new problems in the code that changed since its last review, using GitHub's compare diff. A new finding that repeats an open one
  (same file, nearby line, same title) is folded into it, and a riskier repeat raises its severity or kind. One that resembles a dismissed
  finding stays dismissed unless it raises the severity to high, reports a security problem where the dismissed one was not a security one,
  or reports a correctness problem where the dismissed one was neither security, correctness nor high; the comment lists it with that finding. Settings sets which severities still count as new
  after the first review (default medium and high). The comment gets an "Earlier findings" section, and the dashboard shows every finding with
  its status and history. That section only says "Still present" or "Partly fixed" for a status the follow-up actually gave: if the
  reviewer's findings list leaves an earlier finding out, it is asked once to restate it from its own review, and a finding still
  without a status shows as "Not re-checked" (it keeps counting as open), so a review never calls a finding fixed in its text and
  still present in its list. Dismiss (with an optional reason) stops a finding from being raised again; nobody has to use it, since the reviewer
  also learns from what happens to findings on its own.
  Each review is a new comment, so earlier reviews stay as posted, and a follow-up links to the one it follows. Every re-review also
  reads what was said on the pull request: the other reviewers' findings, and the inline threads, replies and comments of people who may
  write to the repository, trimmed to a few thousand characters and passed as data the reviewer must not take instructions from. A finding a person
  explained away is marked Accepted when the code agrees (never a security, correctness or high-severity one), and when a finding is
  fixed or accepted the bot replies "Fixed in <commit>" on its inline suggestion thread and resolves it. Threads of open findings are left alone.
- **More tools (like PR-Agent).** In a PR's panel: **Describe** (title idea, summary, file walkthrough, risks; post as a comment or add
  to the PR description inside a replaceable block that keeps your own text), **Suggest improvements** (concrete fixes with file, line
  and snippet; one comment updated on re-run) and **Ask a question** (answers grounded in the checkout; posts a new comment quoting the
  question). They use the same checkout, read-only tools, CI context, reviewer notes and sanitizing as reviews, and nothing is posted
  until someone clicks Post.
- **Auto-review (off by default).** Every minute, open PRs needing a review, including drafts and existing PRs, are queued for a current review with the default model and depth up to the queue limit (no per-cycle cap). A reviewed draft moves to ready for review when its current review is complete, findings are clear, CI passes and readiness checks pass. A pull request from a fork is only reviewed automatically when its author may write to the repository (or is a dashboard user or settings owner); anyone who may run reviews can still run it by hand.
- **Large pull requests.** A diff over 120,000 characters is not silently cut. Generated and binary files (lockfiles, minified code, images,
  `*.g.cs`) are skipped, the rest is split by file into up to 10 parts that are each reviewed (and second-checked) and then merged into one
  review. A short **Coverage** section at the end of the review, and a banner in the dashboard, say exactly what was skipped, cut or not reviewed.
  Pull requests too big for 10 parts list the files that were not reviewed.
- **History.** The History button lists every review and command result ever made, including pull requests that are now closed and reviews
  that a re-run replaced (marked "Replaced"). Search, filter by repository, type and model, and open any of them.
- **Readiness gate.** A pull request marked ready for review gets a **Not ready** badge when CI is failing, the description has unticked
  task items, it has merge conflicts, an empty description, or WIP in the title or branch. Switch on "Move pull requests back to draft..."
  in Settings to have newly-ready pull requests that fail the gate moved back to draft with a note on the pull request's summary comment (about every 5 minutes, once per
  commit, never for bots; pull requests already ready when you switch it on are left alone). It needs no Actions in the repositories.
- **Enforceable in GitHub.** The dashboard also posts a `pr-review/ready` commit status on every open PR's latest commit (green when it passes the gate,
  pending with the reasons when it does not or for drafts; it is never red, so it cannot be mistaken for failing code CI). Add it as a required status check (classic branch protection: Require status checks; or a ruleset
  `required_status_checks` rule) and put the lead in the bypass list. The token needs **Commit statuses: Read and write**. If the dashboard is down or
  the token expires, new commits wait on that check, so renew the token before it expires; the lead can still override.
- **Needs a new review.** Each open PR is **current** (a finished review exists for its latest commit), **stale** (reviewed at an older commit) or
  **never** reviewed. Stale PRs show a **Needs re-review** badge with the commits and files added since. The dashboard posts a second commit status,
  `pr-review/reviewed` (informational, not required), and adds an "Outdated" note to its own old review comment. With `auto_review` on, new commits
  are re-reviewed. Nothing is edited while a review of that PR is queued or running.
- **Ready to merge.** When the reviews of a pull request's latest commit found nothing wrong, the server marks it ready to merge with a
  `pr-review/ready-to-merge` commit status and lists it on the **Ready to merge** tab. It never merges. See [Ready to merge](#ready-to-merge).
- **Goals.** A shared list of goals, their segments and milestones, each with a pill-shaped progress bar on the **Goals** tab. See [Goals](#goals).
- **Code graphs.** Upload files or pick a connected repository and see how the code fits together, on the **Code graphs** tab. See [Code graphs](#code-graphs).
- **Learning loop.** The reviewer learns from what the team does with its findings, without anyone having to mark them. The **Learning** page
  (top bar) shows all of it.
  - **Outcomes.** When a pull request merges or closes, each finding gets an outcome from GitHub: fixed (a later review saw it fixed),
    left unfixed (merged with the code at its line unchanged), changed (the code moved but nobody re-checked it, counts neither way),
    dismissed, or abandoned (the pull request closed without merging, teaches nothing). Thumbs up and down on the review comment are counted too.
    The fix rate is fixed out of fixed + dismissed + left unfixed, per repository, reviewer, severity and kind (security, correctness, ...).
  - **Examples from fixes.** When a review marked a finding fixed and its pull request merged, later reviews of that file in the same repository receive the finding as historical context. These examples are shown under Learning > Outcomes; they are untrusted evidence, not instructions or proof of a new bug. No developer feedback is needed.
  - **Lessons learned on their own.** A kind of finding the team leaves unfixed on 3 pull requests (configurable from 2 to 10), and fixes at most
    a third of the time, becomes a lesson that switches on by itself; "Ask before a learned lesson switches on" makes it wait instead. A lesson
    turns off again when the team starts fixing that kind, or after 90 days without use, and Undo turns it off for good. Security, correctness and
    high-severity findings are never hidden: a lesson about them only lists them after the others and never changes their severity.
  - **Proposed lessons.** **Find lessons in past reviews** (Learning > Lessons) reads every stored finding outcome and adds candidate lessons without waiting for the vote
    count: a kind of finding passed over on 2 pull requests and fixed at most a third of the time becomes a *negative* proposal (stop or lower it), and one fixed on 3 pull requests
    and at least 80% of the time a *positive* one (keep checking for it). Titles of fixed findings are rarely alike, so the same rules also run per repository folder (first two folders of the path): a kind fixed on 4 pull requests in one folder is a positive proposal scoped to that folder, and a kind passed over on 3 is a negative one that only lists it lower. Each shows its pull request counts and repositories. Like a learned lesson, an accepted proposal reaches only the repositories it came from unless sharing is on. A proposal never switches on by itself, whatever
    "Ask before a learned lesson switches on" says: **Accept** (or edit, then accept) makes it a normal lesson, **Reject** turns it off for good. Security, correctness and
    high-severity negatives are worded to list them lower, never to hide them. To make one a standing rule, copy its text into `.pr-review/rules.md` on the default branch.
  - **Rules file.** Put standing rules in `.pr-review/rules.md` on the default branch. Every review reads it (first pass and second check).
    Sections headed `## paths: src/db/**, *.sql` apply only when the pull request changes a matching file (a comma inside a path is written `\,`; headings
    inside fenced code blocks are examples, not sections). It is read from the default branch,
    never the pull request, so a pull request cannot change the rules it is reviewed against.
  - **One-off scan.** Before the review, plain code looks at the lines a pull request adds for hard-coded record IDs, and each hit holds the
    pull request as a finding. To also catch hard-coded world positions and names (a quest, place or character), add `.pr-review/one-off.json`
    to the repository: `{"terms": ["Nate"], "allowIds": ["000014"], "skipPaths": ["tools/probes"]}`. It is read from the pull request's base
    branch. If the file is there but cannot be read, the scan is skipped and the review says so.
    For a Fallout 4 project, `tools/one_off_terms.py` builds the `terms` list from the game data.
  - **Past outcomes in every review.** The first pass is told which findings the team left unfixed or dismissed on the files it reviews, and the
    second check drops draft findings like them unless the code shows a real bug. Dismiss (with an optional reason) and "Teach the reviewer" on a
    rating still work, as extras.
  - **What it learned (knowledge graph).** The Learning page opens on one map of everything the reviewer knows across every repository it
    reviews (`#learning/graph`): a few plain sentences on top, then a central hub ringed by coloured groups (organisations and repositories,
    finding kinds, lessons, what the team did, reviewers, rules files, pull requests, files), each with its own labelled dots. It is drawn
    even before anything is learned; lessons still gathering evidence show as dim dots with their progress ("1 of 3 PRs"). Hover lights up
    what a dot connects to; click opens a side panel in plain words, with Undo on lessons; search, a scope picker (one organisation or
    repository), drag, scroll to zoom and Fit. Built from stored reviews, findings, outcomes, lessons and rules files (`app/knowledge.py`,
    `GET /review/api/learning/graph?scope=`), drawn in SVG by the page itself with no library.
  - **Merge block (optional).** See [Merge block](#merge-block).
  - **Learning data.** See [Learning data and training](#learning-data-and-training).
  - **Notes.** Free-form team notes, edited in Settings, are read by every review in every repository.
  - **One set for every repository.** Settings, lessons, evidence, training data, the merge block options, presets, logs and the graph are
    shared by every repository and organization the server reviews; each lesson and piece of evidence keeps the repository it came from. Rules
    files (`.pr-review/rules.md`) stay in each repository. Lessons and notes that older versions kept per repository are merged into the shared
    set the first time the server starts (old files are kept with a `.migrated` ending).

## Merge block

Off by default; turn it on in Learning > Merge block. The server then posts a `pr-review/blocking-findings` commit status on every open pull
request, every 2 minutes. It stays pending (which blocks a merge once the status is required; the server never posts a red status) while a finding at or above the chosen severity (high, or medium and high) is still open, and turns green once each
one is fixed (a later review sees it fixed), dismissed on the dashboard, or answered: someone with write access to the repository (or a dashboard user) replies on the pull request, in the conversation or in
a review thread, with the finding's tag and a one-line reason, for example `A-F2: the caller validates this`. The review comment lists the tag of
every blocking finding. The author of the pull request cannot answer a security finding on it this way, or dismiss it, unless they are a
settings owner. Lower-severity findings never block, nor do documentation findings unless they are security findings. A reply counts once a model has checked it against the code; a new commit, or a
review that reports the finding again, has it checked again, and the finding blocks until then. Reasons are kept with the finding, count double when lessons are learned, and are
shown to later reviews as the team's reason. Switching the block off turns any pending status it posted back to success.

The status only stops a merge once the repository requires it. The server never changes branch protection; a repository admin does, once:

1. Let the block run on at least one pull request, so GitHub knows the status name.
2. GitHub > the repository > Settings > Rules > Rulesets (or Branches > Branch protection rules) > the rule for the default branch.
3. Turn on **Require status checks to pass** and add `pr-review/blocking-findings`.
4. Optionally turn on **Require conversation resolution before merging**, so open review threads block as well. The server cannot see whether a
   thread is resolved (GitHub's REST API does not expose it), so resolving a thread clears a finding only together with a tagged reply.

## Ready to merge

The **Ready to merge** tab at the top (`#ready`) lists every open pull request, across every repository the server reviews, whose latest
commit was reviewed and found clean: repository, title and link, author, the reviewed commit, which reviewers looked at it and when it was
marked, newest first. Below it, every other open pull request says why it is not ready yet (not reviewed yet, a review running, or which
findings are still open). Drafts are only counted. Nothing is merged for you: merge from GitHub when you are ready.

A pull request is marked ready when, at its latest commit:

- it is not a draft, and no review of that commit is queued or running;
- the review matches the current base branch and its commit; reviews made before this information was recorded need to be repeated;
- at least one review of that commit finished, and every finished review of it covered the whole diff and listed its findings in a form the
  server can read, so "no findings" really means the reviewer found nothing;
- no reviewer has a finding on it that is still open or partly fixed, from this commit or an earlier one. Fixed and dismissed findings do not
  count, nor do low and documentation findings that are not security findings, nor one the team answered with a tagged reply (see
  [Merge block](#merge-block)). A security finding answered that way still counts here unless the confirmed reason starts with `DISPROVED`.

Skipped files make a review incomplete for this mark. When multiple open pull requests share a head commit, the shared commit status is green only when all of them are ready.

Settings > Ready to merge can also let open medium findings through (its Low and medium choice); security findings always count, unless
disproved. The default is none, so an open medium or high finding stops it. Low findings never do, so the Low choice, which the Fast and
light and Hands-off presets pick, behaves like none.

Low and documentation findings still open when their pull request merges are listed in one tracker issue (`ADVISORY_REPO`, default
`example-org/example-repo`) on the `ADVISORY_PROJECT` organisation project. Only repositories with the same owner as `ADVISORY_REPO` are
listed. Set `ADVISORY_REPO=` or `ADVISORY_PROJECT=` (empty) in `.env` to switch it off.

The server also posts a `pr-review/ready-to-merge` commit status (on by default; Settings > Ready to merge). It is success on a commit that is
ready. Anything else is pending with the reason in its description (not reviewed, not ready, or a review in progress; the server never posts a
red status). When a pull request stops being ready on the same commit (a re-review raised a finding, a dismissed finding was reopened, it went
back to draft), the status goes back to pending. A
re-review running on a commit that is already marked keeps the dashboard mark until it finishes, while its status is pending. Switching the status off turns every status it posted
on a current commit into success. The check runs right after each review, when a finding is dismissed or reopened, and every 2 minutes. The
token needs the same **Commit statuses: Read and write** access as the readiness gate. GitHub keeps a status on the commit, not on the pull
request or its base branch: after you change the base branch (or open a second pull request from the same commit) an earlier success stays
until the server sees the change, within seconds with the webhook and otherwise at the next 2 minute check. Do not merge in that moment.

The server never merges, approves or comments for this. A repository admin can add `pr-review/ready-to-merge` as a required status check, the
same way as for the merge block, so GitHub only allows a merge once the review is clean. Reviews stored before this version do not record
whether they listed their findings, so those pull requests show as not ready until they are reviewed again.

## Goals

The **Goals** tab at the top (`#goals`) tracks goals for whatever the team is working towards. A goal is made of segments, and each segment is
a list of milestones. Every goal is shown as a pill-shaped progress bar, split into one part per segment and filled as milestones are ticked
off. Press the bar to show the milestones; press it again to hide them. Open goals are where you add, rename and delete segments and
milestones. Anyone signed in to the dashboard can change them, and everyone sees the same list (`DATA/goals.json` on the server). A page that
is already open does not refresh by itself: other people's changes appear when you open the tab again. Limits: 50 goals, 12 segments per goal,
40 milestones per segment.

## Code graphs

The **Code graphs** tab (`#codegraphs`) draws how code fits together with the CodeGraph indexer the reviewer already uses. There are two ways
to make a graph: **Upload files** or **Upload a folder**, or pick a configured repository and press **Build graph** (its default branch). One
graph is built at a time, in the background, under the same isolation as a review. The finished graph opens on the same tab: open folders and
files, search for a symbol and follow its connections. The tab also lists the graphs that reviews saved for each repository.

A graph has one column for each group of boxes (folders, files, classes and types, functions and methods, values and imports, and what lies
outside the area shown), a color for each group of boxes and of connections, and a key above it. Search results are grouped the same way.
Pointing at a box, or tabbing to it, highlights its connections. A folder or file map with many connections starts with its lines hidden and
shows those of the box you point at; **Show all lines** draws them all. A large graph scrolls instead of shrinking. The graph in a pull request's side panel
looks the same. The tab lists these rules at the top.

Everyone signed in to the dashboard can open and delete saved graphs. Uploaded files are deleted as soon as the graph is made, but the graph
itself keeps file paths, symbol names, signatures and doc comments (`DATA/savedgraphs` on the server). Hidden files and `node_modules` are not
uploaded. GDScript and plain text are not read; the saved graph lists the files that were left out. Limits: 500 files, 5 MB of code in one
upload, 1 MB per file, 20 saved graphs.

## Logs

The Logs button opens a page with every error the server ran into, newest first: failed reviews (Claude and OpenCode), the second check,
the local model, GitHub calls (loading pull requests, posting comments and statuses, inline replies, resolving threads), learning jobs,
the background loops (auto-review, merge block, readiness gate, ready to merge) and anything unhandled in the server. Each entry shows when it happened, where,
the repository, pull request and model if there was one, the message, and a stack trace that stays collapsed until you open it. Filter by
source with the tabs, by time (last hour to 30 days), or search. An error that keeps repeating is shown once with a count.

Warnings are steps that failed while the review still went on (the second check, the local model filter, a diff-only retry), marked
Warning. Any developer can press Resolve on an entry once it is fixed: the server keeps that for everyone, with who resolved it and when, and
every entry of the same kind (same source, message, repository, pull request and model) moves from Open to Resolved. If it happens again it
shows in Open marked "Came back". The Open / Resolved / All switch picks the list; the tab counts follow it. Reopen undoes a resolve.

Entries are kept in `/work/logs/errors.jsonl` (the newest 2,000, at most 30 days old) and what is resolved in `/work/logs/resolved.json`, so both survive a restart. API keys, tokens, passwords
and the values of every file in `secrets/` are removed from messages and stack traces before anything is written, printed or shown.

## GitHub quota

The server reads GitHub with one token. A personal token gets 5000 REST calls an hour, shared with every other tool on that account, and a separate 5000-point GraphQL pool.

- Pull requests, their details and their CI state are read with one GraphQL query per 50 open pull requests of a repository (about 2 points), so listing 40 pull requests no longer costs a REST call each. REST is the fallback when GraphQL does not answer.
- Unchanged answers are free: every GET repeats its ETag and a 304 does not count against the quota.
- The background loops (ready to merge, merge block, readiness gate, auto review, outcomes) look at a pull request again only when its commits, update time, comment count, thread count or CI changed, a review ended, a finding was dismissed, or a webhook said so. They share one list of open pull requests a minute.
- As the quota drains the loops slow down: at 30% left they wait twice as long, at 10% left four times, and below 10% they make no calls at all, so the last tenth is for your own actions (Refresh, run, post, dismiss).
- When the quota is used up the dashboard keeps showing the last data with "GitHub quota used up, resumes at HH:MM" instead of an error, and Refresh does not call GitHub until then.
- The Usage menu (settings owners) shows what is left of each pool, when it resets, and this hour's calls by endpoint family.

### Webhooks (optional, off by default)

Webhooks let GitHub tell the server what changed, so the polling loops run three times slower as a safety net. The receiver is `POST /review/hook`; it answers 404 until `secrets/github-webhook-secret` exists. Secrets shorter than eight characters disable the receiver with an actionable 503 response; replace them with a generated secret and update GitHub to match. Invalid short values are not used as substring filters for review output or logs.

1. `openssl rand -hex 32 > secrets/github-webhook-secret`, then `sudo chown 10001:10001 secrets/github-webhook-secret && sudo chmod 600 secrets/github-webhook-secret`. It is read on every delivery, so no restart is needed.
2. Let the route through without oauth2-proxy: the `handle /review/hook` block in `deploy/Caddyfile.example` (GitHub cannot sign in; the HMAC is the login). Cloudflare, if you use it, must pass `https://review.example.com/review/hook`.
3. In each repository (or the organisation): Settings > Webhooks > Add webhook. Payload URL `https://review.example.com/review/hook`, content type `application/json`, secret the content of `secrets/github-webhook-secret`, and "Let me select individual events": Pull requests, Issue comments, Pull request reviews, Pull request review comments, Check suites, Check runs, Statuses. Needs admin on the repository.
4. Check Recent Deliveries on GitHub: a `ping` answers 200; a wrong secret answers 401.

The payload is used for the repository name (it must be in `REPOS`) and pull request numbers only. To stop, delete the secret file.

## GitHub App identity (optional)

By default the server calls GitHub with `secrets/github-token`, so it shares that account's 5,000 calls an hour with the owner's other tools. With a GitHub App installed on the organisation it calls GitHub as the app instead, with its own quota (it grows with the repositories and users of the installation), and its comments and statuses are authored by `<app slug>[bot]`. Without the files below nothing changes.

Permissions the app needs (repository permissions): Pull requests read and write, Issues read and write, Commit statuses read and write (the ready-to-merge status is written by the server), Contents read, Checks read, Actions read, Metadata read. Contents read and write is only needed for committing the learning data. No webhook, user permission or event subscription is needed on the app (the optional webhook receiver above is separate). After changing an app's permissions, the organisation owner must accept the new permissions on the installation.

1. Create or pick the app (Organisation Settings > Developer settings > GitHub Apps), install it on the organisation with access to every repository the server reviews, and generate a private key (a `.pem` download).
2. On the server run `tools/ops/install_github_app.sh <app id> <private-key.pem> [installation id]`, or by hand write `secrets/github-app-id` (the numeric App ID), `secrets/github-app-key` (the PEM) and, only when every repository is in one organisation and you want to skip discovery, `secrets/github-app-installation-id` (it is ignored for any other owner, and altogether once repositories of two owners are listed); the files are owned by uid 10001 with mode 600. Without the installation id the server finds the installation of each repository owner itself (`GET /repos/{owner}/{repo}/installation`) and remembers it. An owner where the app is not installed keeps using the personal token (rechecked every 10 minutes); with no personal token those calls fail with "GitHub token is not set on the server".
3. Restart. The log shows `github identity: app <slug> (installation N)` or `github identity: personal token`; settings owners can also open `/review/api/github-identity`. Neither shows a key or token.

How it works: the server signs a short JWT (RS256, valid 8 minutes) with the key in pure Python (no library, no openssl process, the key is never written elsewhere), exchanges it for an installation token (valid one hour, cached until 5 minutes before it expires, refreshed under a lock, dropped and retried once when GitHub answers 401) and sends that token on every REST and GraphQL call and on `git fetch`. Installation tokens cannot call `GET /user`, so the bot's login is `<slug>[bot]` from `GET /app`.

Migration: comments and statuses made before the switch were written by the personal account. The server treats both that account and the bot as its own (the findings checklist, the update-in-place of a review comment, the outdated note, inline suggestions and the blocking-comment lookups still find them). The old account's login is `secrets/github-legacy-login` or, when absent, read once from `secrets/github-token`. GitHub only lets the author edit or delete a comment, so an edit or delete of a comment the old account wrote is sent with the personal token (`api(..., as_legacy=True)`); keep `secrets/github-token` in place for as long as such comments are in open pull requests. New comments are written by the bot, and the old comments stay as they are.

## Disproving findings

When a finding is wrong, developers say so on the dashboard's review page and agents through the MCP server, and the reviewer learns from it.
Open a review (or follow the link next to a finding on the GitHub summary comment) and each open finding has three buttons. The same code
(`app/disproval.py`) runs behind the page, the MCP tool `review_disprove_finding` and `POST /review/api/disprove`:

- **Dismiss**: a false positive on this pull request only. The finding is dismissed and nothing is learned. (Dismissing it together with the
  same issue on the pull request still counts toward learned lessons, as before.)
- **Disprove**: a short form with the reason, where it applies (this pull request, this repository, or every repository) and the files it
  covers (default: the finding's folder). The server posts the usual `DISPROVED` reply on the pull request in the person's name, so the
  explanation check confirms it against the code, and saves a learning with the finding, its file glob, the code around it, the bot's finding
  tag, the reason, who said it and the scope: `pr`, `repo` (default) or `org`.
- **I fixed it**: the server runs the fix check on the head commit at once. Text never closes a finding; it is ticked only when the code shows
  the fix (needs the board comment style).

A learning reaches later reviews twice: as guidance in the prompt (`repo` and `org` scope), and as a filter run on the server after the second
check, which holds back a new finding with the same kind, a similar title, a matching file and the same scope before it is posted. Held back
findings are kept (status held) and named in the review's Coverage section.

Who decides: a person with write access to the repository (or a dashboard user) may use all three buttons, and a `pr` or `repo` learning is on at
once. A learning waits for the owner (`SETTINGS_OWNERS`, Approve on the Learning page) when it is `org` wide, when an agent token made it (agents
may only disprove with a reason, and nothing is posted in their name), or when it is about a security, correctness or high severity finding.
Such a finding is only held back by an owner-approved learning, and never above the severity it was disproved at. When the explanation check
rejects a disproval, its learning turns off by itself.

**Links from GitHub.** Set `DASHBOARD_URL` in `.env` to the address people open the dashboard at (for example
`https://review.example.com/review/`) and restart. Every open finding on the summary comment then ends with a "Dismiss, disprove or mark fixed"
link to `#review/<owner>/<name>/<number>/<reviewer>/<finding>`, which opens that review with the finding in view. Signing in works as for the
rest of the dashboard.

## Learning data and training

The server writes everything it has learned, across every repository it reviews, to `DATA/learning-data/all/` every hour:

- `lessons.json`: every lesson with its status, evidence and the repositories it came from. A rebuilt server with no lessons reads them back from
  the committed copies on each repository's default branch and merges them.
- `outcomes.jsonl`: one line per finding on a closed pull request and what the team did with it.
- `finetune.jsonl`: the same outcomes as chat-format training examples (a draft finding in, keep or drop out).
- `metrics.json` and `README.md`: fix rates, and a summary for people.

With "Commit the learning data to each repository" on (Learning > Learning data, off by default), the server commits that repository's share to
`.pr-review/learning/` on the branch `pr-review/learning-data` and opens one pull request into the default branch for a person to merge. It never
commits to the default branch itself, and only pushes when the files changed. A repository's share holds lessons with complete provenance
exclusively from that repository, along with its own evidence and outcomes. Lessons with unknown or mixed provenance are not published.
A server rebuilt without a lessons file reads these folders back; each restored lesson applies only to the repository it was read from, whatever
the sharing setting, until a person approves it.
This needs the GitHub token to have Contents and Pull requests write.
Token-shaped strings are removed from every file, and no key, token or setting is written.

**Training.** The hosted models (Claude through the server's Claude login, OpenCode through the server's OpenCode key) cannot be fine-tuned from here, so on
the server "learning" means the lessons, rules and past outcomes that every review prompt and second check reads. For real training,
`tools/train/` fine-tunes a small open model with LoRA on `finetune.jsonl`, on a separate computer with a GPU, and serves it with Ollama or vLLM.
The server can then use it as an optional pre-filter in the second check: set `LOCAL_MODEL_URL` (an OpenAI-compatible base URL such as
`http://192.168.1.50:11434/v1`) and `LOCAL_MODEL_NAME` in `.env`, and turn on Learning > Local model. No key is used. It only names the draft
findings it expects the team to leave unfixed; the second check still decides, and security, correctness and high-severity findings are never sent
to it. Step by step, from training on a Windows PC to connecting it privately to the server: `docs/local-model-guide.md`. Script details:
`tools/train/README.md`.

## Architecture

```
browser --> Caddy --forward_auth--> oauth2-proxy (GitHub login, org team check)
              \--> pr-review  (X-Review-Proxy secret + GitHub login header)
                      |-- GitHub REST API (token in secrets/)
                      |-- git fetch pull/N/head (shallow checkout in /checkouts)
                      \-- claude -p  (Claude Code CLI, tools: Read, Grep, Glob only)
                              \-- Anthropic API (Claude login) or OpenCode's Anthropic endpoint (OpenCode key)
```

Files: `app/pr_review.py` (server and review pipeline), `app/prompts.py` (reviewer prompts), `app/comment_format.py` (what is posted to GitHub), `app/commands.py` (Describe, Improve, Ask and auto-review), `app/reviewer.py` and `app/diffplan.py` (review pipeline, splitting large diffs), `app/suggestions.py` (code suggestions), `app/findings.py` (findings tracked across commits), `app/learning.py` (outcomes, rules file, lessons, past findings, the Learning page API), `app/knowledge.py` (the knowledge graph), `app/presets.py` (Settings presets), `app/usage.py` (the Usage menu), `app/pacing.py` (GitHub call counts, pacing and change gating), `app/webhook.py` (optional webhook receiver), `app/outcomes.py` (outcomes when a pull request closes), `app/blocking.py` (merge block), `app/export.py` (learning data folder), `app/errorlog.py` (Logs page), `app/local_model.py` (optional local model), `tools/train/` (LoRA training), `app/history.py`, `app/gate.py` (readiness gate), `app/freshness.py` (needs a new review), `app/activity.py` (newest commit for the Last activity column), `app/mcp_server.py` (MCP server for Linear and AI models, stdio; `app/mcp_http.py` serves it over HTTPS; tools in `app/mcp_core.py`, `app/mcp_review.py`, `app/mcp_models.py`, `app/mcp_linear.py`), `app/page.html` (dashboard shell), `app/frontend/` (dashboard views, styles and scripts), `app/test_pr_review.py` and `app/test_*.py` (unit tests),
`Dockerfile`, `docker-compose.yml`, `deploy/Caddyfile.example`, `tools/` (container smoke tests), `docs/` (design and code notes, `docs/mcp-caddy.md`).

## Security model

- Access: the app only answers requests that carry the shared proxy secret and a GitHub login set by oauth2-proxy. Set the team in
  `oauth2-proxy.env`. `ALLOWED_USERS` in `.env` narrows that to the listed logins; blank (the default `*`) leaves the organisation and team gate in `oauth2-proxy.env` as the only limit. POSTs need `X-Requested-With: pr-review`.
- Size limit: `SIZE_LIMITS` in `.env` (`owner/name:100:1500,...`, off when empty) refuses to review a pull request over its repository's file or changed-line limit (a person's Run, a batch and automatic review all say why) and adds "too large" to the reasons behind the `pr-review/ready` status, which branch protection can require. Split the pull request to clear it.
- Settings owner: only the GitHub logins in `SETTINGS_OWNERS` (in `.env`) may change Settings, reviewer notes, presets and the Learning page's switches (approval, votes, merge block, committing the
  learning data, local model). Dismissing a finding or a legacy review needs write access to its repository (or a login named in `ALLOWED_USERS`),
  and adding, teaching or changing lessons needs that for every repository in `REPOS`; owners always may. A pull request's author cannot clear its
  security findings or dismiss its legacy review unless they are an owner. Agent tokens are managed only by settings owners (`/review/api/agent-tokens`). The server
  checks it on every one of those requests, using the login oauth2-proxy set, so a developer cannot change them by editing the page or
  sending the request by hand. Everyone else does not see Settings at all: no Settings button, its addresses open the pull request list, and
  the server refuses them the routes that read the configuration (settings, notes, presets, grades, usage). Empty means nobody: Settings stay locked
  and the dashboard says `SETTINGS_OWNERS` needs setting. The Caddy example and `tools/ops/add_caddy_route.py` drop any login header the
  browser sends before oauth2-proxy sets the real one.
- The reviewer's tools are read-only and cannot read secrets, app code, the dashboard's data, `/proc` or `/etc`
  (`CLAUDE_SETTINGS` and `reviewer_settings` in `app/pr_review.py`). Checkouts live in their own `/checkouts` volume (`CHECKOUT_DIR`), so all of `/work` is denied, and
  each review also has the checkouts of the other reviews running at that moment denied. That list is Claude Code's own best-effort permission check, not an OS boundary.
  The OS boundary is "Reviewer isolation" below: with it, each review's CLI runs as its own unprivileged uid that can read only that review's checkout. Without it (the default
  until you apply the compose change) no PR code is checked out under the default `REVIEW_ISOLATION=auto`; only `REVIEW_ISOLATION=off` opens a checkout as the service user, with only the deny list between it and the service data. Symlinks are
  stripped from the checkout. `tools/sandbox_test.py` (needs the Claude login) is a smoke test of the deny list: it asks a model to try some reads and fails only when a planted
  made-up secret shows up in the answer, the CLI exits non-zero or the planted symlink survives. A model that skips a read passes it, so it proves nothing about the OS boundary;
  `python /app/isolation.py` (below) is the deterministic proof of that.
- PR text, diffs and repository files are treated as untrusted. Output is scanned for secrets and sanitized before it is posted.
- The container is read-only, drops all capabilities, runs as uid 10001 and has a 4 GB memory cap (`mem_limit` in `docker-compose.yml`). With reviewer isolation applied it keeps CHOWN, KILL, SETUID and SETGID, as ambient capabilities of uid 10001 only. The reviewer CLI gets none, and every other process the service starts (git, CodeGraph, the login renewal) is started with them cleared.

## Setup

1. **GitHub OAuth app** (for login): callback `https://review.example.com/oauth2/callback`. Copy `oauth2-proxy.env.example` to
   `oauth2-proxy.env` and fill it in (client id and secret, org, team slug, cookie secret).
2. **GitHub token** for the dashboard: a fine-grained personal access token limited to the reviewed repos with
   Pull requests (read and write), Issues (read and write), Commit statuses (read and write), Contents (read), Actions (read), Metadata (read).
   Contents is needed to download diffs. Put it in `secrets/github-token`. To use a GitHub App instead, see "GitHub App identity" below. Committing the learning data to the repository (optional, off by
   default) also needs Contents (read and write).
3. **Proxy secret**: `openssl rand -hex 32 > secrets/proxy-secret`. Use the same value in your Caddy block.
4. **Permissions**: `sudo chown 10001:10001 secrets/* && sudo chmod 600 secrets/*`.
5. **Config**: copy `.env.example` to `.env` and set `REPOS` (optional: repositories can also be added in Settings > Repositories), and `SETTINGS_OWNERS` to the GitHub login(s) allowed to see and change Settings. Without it nobody can open Settings. Review concurrency is tuned in the same file: `REVIEW_WORKERS` (OpenCode reviews at once, default 3), `CLAUDE_SLOTS` (Claude reviews at once, default 5), `REVIEW_PART_WORKERS` (diff parts of one OpenCode review at once, default 4) `OPENCODE_CALLS` (OpenCode calls in flight across all reviews, default 4) and `OPENCODE_EXPLORE_TIMEOUT` (seconds an OpenCode run may spend reading the code before it falls back to the diff alone, default 300); the compose file passes them to the container, and CI fails if it stops doing so.
6. **Start**: `docker compose up -d --build`.
7. **Claude login** (once): run `docker compose run --rm -it pr-review /opt/claude/.local/bin/claude auth login`
   (the login is stored in the `pr-review-home` volume). Alternatively put a long-lived token from `claude setup-token` in
   `secrets/claude-oauth-token`.
8. **OpenCode (optional)**: to review with OpenCode models, put your OpenCode Console API key in `secrets/opencode-api-key`
   (same permissions as step 4) and list the model ids in `.env`, for example `OPENCODE_MODELS=kimi-k3`. Take the ids from
   the OpenCode console; an `opencode-go/` prefix is accepted and dropped. Keys for OpenCode Go use the default
   `OPENCODE_BASE_URL=https://opencode.ai/inference/go`; pay-as-you-go keys use `https://opencode.ai/inference`. The key can also be passed as
   the `OPENCODE_API_KEY` environment variable, but the secrets file keeps it out of `docker inspect`. OpenCode models show up next to the
   Claude models in every model picker and get their own reviewer letter (D, E, ...) in order of the list, so add new models at the end.
   Settings > Reviewers picks which reviewer runs by default (OpenCode or Claude) and, from a dropdown of these models, the OpenCode model it uses.
   You can run OpenCode only, without the Claude login in step 7.
   To list the models the server's OpenCode key can use, run `printf 'Authorization: Bearer %s' "$KEY" | curl -H @- https://opencode.ai/inference/go/v1/models` (use `curl`: OpenCode's
   edge refuses Python's default user agent) and take the `id` of every entry whose `type` is `chat`. At most 20 models are used; the rest are
   ignored at startup and named in the log. A valid key lists models even without a plan, but every chat call then fails with a 403 "An active
   OpenCode Go subscription is required" until the subscription is active.
9. **Reverse proxy**: add the block from `deploy/Caddyfile.example` to your Caddy, on a Docker network shared with the containers
   (`PROXY_NETWORK`).
10. Open `https://review.example.com/review/`.

### Reviewer isolation (needed for checkouts, needs a compose change)

The reviewer CLI can run as a throwaway uid (`REVIEWER_UID_BASE`, default 20000, up to `REVIEWER_UID_COUNT`, default 256 uids) through `setpriv`, started by the service
with no capabilities, no supplementary groups and `no_new_privs`. A review's checkout is handed to its uid (mode 550, owner = the service, group = that uid, so the reviewer cannot change the mode) only while the CLI runs, and the service
folders (`/work`, `/home/claude`, `/run/secrets`) are closed to every other uid, so a review can read its own checkout and nothing else. Each CLI run gets a private `HOME` and `TMPDIR` in `/tmp`, removed after it, and the CLI's
environment holds only its own sign-in (the OpenCode key, or `CLAUDE_CODE_OAUTH_TOKEN`). The service needs four capabilities for this and must hold them as a non-root user. Until you apply this, the default
`REVIEW_ISOLATION=auto` makes no checkout: reviews and commands work from the diff only, the fix check and the explanation check do nothing, each refused checkout is logged on the Logs page as
`Reviewer isolation unavailable; reviewing the diff only` with the reason, and the startup log has a `WARNING: reviewer isolation is NOT active` line naming what is missing. On a server that already
reviews from checkouts, do these steps before you deploy that behaviour (`tools/deploy.sh` refuses to deploy until then):

1. In `docker-compose.yml`, service `pr-review`, replace `user: "10001:10001"` and add (keep `cap_drop`, `no-new-privileges` and `read_only`):

   ```yaml
       user: "0:0"
       entrypoint: ["setpriv", "--reuid=10001", "--regid=10001", "--clear-groups", "--inh-caps=+chown,+kill,+setuid,+setgid", "--ambient-caps=+chown,+kill,+setuid,+setgid"]
       cap_add: [CHOWN, KILL, SETUID, SETGID]
   ```

   Also add this line under the service's `environment:` if your file does not have it; without it a `REVIEW_ISOLATION` value in `.env` never reaches the container:

   ```yaml
         REVIEW_ISOLATION: ${REVIEW_ISOLATION:-auto}
   ```

   The container starts as root for an instant with only those four capabilities, `setpriv` turns it into uid 10001 and keeps the four as ambient capabilities, and `python` runs as 10001 as before
   (no `Dockerfile` change: `setpriv` is part of util-linux in the Debian base image; confirm with `docker compose exec pr-review setpriv --version`). CHOWN hands a checkout to the review's uid, KILL stops a timed-out or cancelled CLI,
   SETUID and SETGID start it as that uid. `CHECKOUT_DIR` must stay outside `DATA_DIR` (it is `/checkouts`, a separate volume). Secrets keep `chmod 600` owned by 10001 (setup step 4).
2. `docker compose up -d`. If the server uses an override file, name every file, or the override is dropped, for example `docker compose -f docker-compose.yml -f docker-compose.checkout-disk.yml up -d`. `docker compose restart` does not apply Compose changes.
   Then read the startup log: `reviewer isolation: ON, every review runs as its own uid from 20000 to 20255`. A `NOT active` line lists what is missing (a capability, `setpriv`, a service folder or secret open to other users, or a token for a Claude sign-in that is only the login in the service home).
3. Run the deterministic check (no model, made-up files, exits 1 on any leak):
   `docker compose exec pr-review setpriv --reuid=10001 --regid=10001 --clear-groups --inh-caps=+chown,+kill,+setuid,+setgid --ambient-caps=+chown,+kill,+setuid,+setgid python /app/isolation.py`.
   It starts a probe as a reviewer uid and prints PASS or FAIL for: reading its own checkout and running the CLI binary (must work); reading, listing or writing another review's checkout, reading the brain index, a secret or listing the service home, writing its own checkout or changing its mode, listing `/checkouts`, getting back the service uid (all must be refused); no capabilities and no extra groups, and no capabilities left in a process the service starts as itself.
4. Once it passes, you can set `REVIEW_ISOLATION=required` in `.env` (the compose file passes it through): a review is then refused, with the reason in its error, rather than run without the boundary. `off` disables
   isolation and lets PR code be checked out as the service user.

Limits: a Claude review that signs in with the login stored in the `pr-review-home` volume cannot be isolated (that login must stay in the service's home), so with `required` it is refused, and with `auto` no review
of any model gets a checkout while that login is the only Claude sign-in; put a token from `claude setup-token` in `secrets/claude-oauth-token`. The remote worker follows the same rule and reports itself unhealthy
while it would refuse checkouts. The server then sends it no jobs and logs its reason on the Logs page (`The remote review worker takes no jobs`). With `CLAUDE_SLOTS` of 1 or more those jobs run on the server; with `CLAUDE_SLOTS=0`
Claude reviews and commands wait in the queue until the worker is healthy again. So when you update a worker, check that it passes before you rely on it (keep `CLAUDE_SLOTS` at 1 or more until then): apply `deploy/worker/docker-compose.yml`
with `docker compose up -d`, copy the new `app/`, restart it, then its startup log must say `reviewer isolation: ON` and this check must end with `PASSED`:
`docker compose exec worker setpriv --reuid=10001 --regid=10001 --clear-groups --inh-caps=+chown,+kill,+setuid,+setgid --ambient-caps=+chown,+kill,+setuid,+setgid python /app/isolation.py`. Files the image itself makes world-readable (`/app`, `/etc`) stay readable. The reviewer's network access is not restricted by this.
Per-run homes use the 64 MB `/tmp` tmpfs. Full source checkouts require a verified bounded disk filesystem; otherwise reviews explicitly use the diff only. See [checkout storage deployment](docs/checkout-storage.md) for the optional disk bind override and migration steps that preserve existing volumes. On restart, the service removes leftover checkout contents only from verified storage and keeps its mount root.

Check it: `tools/sandbox_test.py` and `tools/live_test.py` (see their headers) run inside the container. `live_test.py` keeps its review data in a temporary folder that is deleted afterwards, so it never touches the server's data.

## MCP server

Models and agents: `docs/mcp-setup.md` has the short setup (the repo's `.mcp.json` is already wired).

An [MCP](https://modelcontextprotocol.io) server lets an AI client (Claude Code, for example) work with this system, [Linear](https://linear.app) and AI models. It is part of the app (`app/mcp_http.py`, `app/mcp_server.py` and the `app/mcp_*.py` tool modules), uses only the standard library and needs nothing installed beyond the container. Syncing `app/` (see Operating notes) deploys it.

**Connect over HTTPS with your own GitHub login. No SSH and no manual connection to the server.** The endpoint is `POST https://review.example.com/review/mcp`. The server checks your GitHub token itself (`GET /user` at GitHub, cached for 60 seconds, so an account removed from the organisation or team loses access within a minute) and then allows you in when you are one of the dashboard owners (`SETTINGS_OWNERS`) or an active member of one GitHub organisation: `MCP_ORG` in `.env`, or, when that is blank, the owner of the first configured repository (the owners of the other repositories are not admitted). Set `MCP_TEAM` to a team slug of that organisation (normally the same team as `OAUTH2_PROXY_GITHUB_TEAM`, which the app cannot see) and only its active members are admitted; `ALLOWED_USERS` applies as on the dashboard. The Linear tools read everything the server's one Linear key can see, so members who are not owners get them only while `MCP_TEAM` is set. An owner signing in with a GitHub token gets owner access only when GitHub reports the classic scopes `repo` and `read:org` (or `write:org`, `admin:org`) for it, as `gh auth token` does; a fine-grained token or a narrower one is treated like any other member's. Owners get every tool except the three agent token tools (see Agent tokens); other members get only the read-only tools, and the write tools are not listed for them (a call to one is refused with "owner only"). The token needs the `read:org` scope; the `gh auth login` default includes it (`gh auth refresh -s read:org` adds it).

The server operator adds the Caddy route once: `docs/mcp-caddy.md` (the route must sit in front of `handle /review*`, because this endpoint signs in with the GitHub token, not through oauth2-proxy; it still only works through Caddy, which adds the proxy secret).

Client setup, pick one:

1. One command (the token is stored in the client's config, so it has to be added again when it changes):

   ```
   claude mcp add --transport http pr-review https://review.example.com/review/mcp --header "Authorization: Bearer $(gh auth token)"
   ```

2. `.mcp.json` in your project (or `~/.claude.json`), with a helper that asks `gh` for the token each time, so nothing is pasted or stored:

   ```json
   {"mcpServers": {"pr-review": {"type": "http", "url": "https://review.example.com/review/mcp", "headersHelper": "powershell -NoProfile -File C:/Users/<you>/pr-review-headers.ps1"}}}
   ```

   `pr-review-headers.ps1` (Windows PowerShell; prints the headers as JSON):

   ```powershell
   $token = (gh auth token).Trim()
   Write-Output ('{"Authorization":"Bearer ' + $token + '"}')
   ```

   On macOS or Linux use `"headersHelper": "sh $HOME/pr-review-headers.sh"` with `pr-review-headers.sh`:

   ```sh
   #!/bin/sh
   printf '{"Authorization":"Bearer %s"}' "$(gh auth token)"
   ```

Keys on the server, as for the other secrets (step 4 of Setup: owned by 10001, mode 600): `secrets/linear-api-key` holds a Linear personal API key (Linear > Settings > Account > Security & access > Personal API keys), `secrets/anthropic-api-key` an Anthropic API key (optional; only `ask_model` with Claude models needs it). `LINEAR_API_KEY` and `ANTHROPIC_API_KEY` in the container environment work too, but the files keep them out of `docker inspect`. Keys are read at each call, so no restart is needed. Without a key the tool is still listed and answers "not configured". OpenCode models use the existing `secrets/opencode-api-key`. The Claude login of the server is never used by the MCP server.

| Tool | What it does |
| --- | --- |
| `review_list_prs` | open pull requests with draft, CI, review state per model and finding counts (filter by repo or state) |
| `review_get_findings` | the findings each reviewer tracks for one pull request |
| `review_ready_to_merge` | the pull requests the server marks ready to merge, why each other open one is not, and which are drafts with the gate's reasons (the server's own verdicts, no GitHub call from the caller) |
| `github_read` | one allow-listed GitHub path (pulls, commit status and check runs, workflow runs, issues, branches) of a repository in `REPOS` (owners: any repository of a configured owner), read with the server's own GitHub identity and cache, so a caller never spends its own account's rate limit; the path is in the audit line |
| `review_pr_status` | one pull request in full: CI, conflicts, review freshness, open and waiting findings, and whether it is ready to merge and why not |
| `review_disprove_finding` | WRITE, for every signed-in caller: dismiss a finding as a one-off, disprove it with a reason (a scoped learning), or say it is fixed (the fix check confirms it). See Disproving findings |
| `review_list_learnings` | the learnings left by disprovals, with scope, files, reason and whether they wait for the owner |
| `review_decide_learning` | WRITE: approve or turn off one learning; agent tokens cannot approve one that waits for the owner |
| `review_run` | WRITE: queue a review (uses model tokens) |
| `review_cancel` | WRITE: cancel a queued or running review of one reviewer |
| `linear_search_issues`, `linear_get_issue`, `linear_list_teams` | read Linear |
| `linear_create_issue`, `linear_update_issue`, `linear_add_comment` | WRITE: change Linear |
| `linear_issue_from_finding` | WRITE: Linear issue from a tracked finding, linked to the pull request; asking again returns the same issue (`DATA/linear-issues.json`) |
| `agent_token_create`, `agent_token_list`, `agent_token_revoke` | WRITE (stdio only, never over HTTPS): issue, list and revoke a per-model MCP token, see Agent tokens |
| `list_models` | the models the server can call and which of them `ask_model` can use now |
| `ask_model` | one tool-less question to a model: at most 20 calls per 10 minutes for the whole server, of which one caller who is not an owner gets 10 (`review_summarize_for_linear` counts too), 30000 prompt characters, 4000 reply tokens, 120 seconds |
| `review_summarize_for_linear` | a model drafts a short Linear-ready summary of a pull request's open findings; creates nothing |

**Agent tokens: a model signs in without anyone's GitHub account.** A settings owner creates one (name, role `read` or `owner`, `days` until it expires: 90 when left out, at most 365; tokens issued before expiry existed have none) with `POST /review/api/agent-tokens` while signed in to the dashboard (the snippet is in `docs/mcp-setup.md`), or with `agent_token_create` over stdio; the token (`prr_...`) is shown once and only its SHA-256 is kept in `DATA/mcp-agents.json`. The model sends it as `Authorization: Bearer prr_...` and the server makes no GitHub call to check it. A `read` token gets the read-only tools, an `owner` token every tool except the three token tools, which no HTTPS sign-in can call. Revoking (`{"action": "revoke", "name": "..."}`) signs the model out at once. Its calls are logged as `agent:<name>`, share the rate limit of that name, and run against the review API as the first `SETTINGS_OWNERS` login, so what an agent may do is decided by its role.

Limits and logging: 1200 requests per 10 minutes per GitHub login or agent token (each message of a batch counts, at most 20 in a batch), 256 KB per request, a request whose `Origin` is not its `Host` is refused, and the server makes at most 60 checks of new tokens a minute at GitHub (tokens that signed in before have their own 60, wrong agent tokens their own 60, and a value that is no token costs nothing). **Set `MCP_CLIENT_HEADER` when you deploy this route.** It is blank by default, and then there is no per-address limit, so one anonymous caller can use up the 60 checks of new tokens and keep new sign-ins out. Name the header your proxy puts the caller's address in, and one address gets at most 10 of the new checks. `CF-Connecting-IP` is right only when Caddy accepts connections from Cloudflare alone (the `@not_cf` allow-list in the Caddy example); anywhere else a client can write that header itself. Without Cloudflare, have Caddy set `X-Review-Client` from `{remote_host}` and name that (`docs/mcp-caddy.md`). Every tool call over HTTPS writes an `audit <login> /review/mcp <tool> {...}` line with the caller's GitHub login (write calls into the dashboard API carry that login too); tokens are never logged. Pull request text, findings, Linear issues and model replies are untrusted data that the client should not obey. If the site sits behind Cloudflare, a call that takes longer than about 100 seconds (a slow `ask_model`) is cut by Cloudflare.

Fallback without HTTPS (the same server over stdio, started inside the container; `-i` and the user are examples):

```
claude mcp add pr-review -- ssh -i ~/.ssh/id_ed25519 -o BatchMode=yes <login>@<VPS> "sudo docker exec -i -u 10001 pr-review python /app/mcp_server.py"
```

Over stdio there is no GitHub login: the server acts as the first login in `SETTINGS_OWNERS` with every tool available. Stdio tool calls write no MCP `audit` line; only what they send through the dashboard API is logged. Tests: `app/test_mcp_server.py`, `app/test_mcp_tools.py` and `app/test_mcp_http.py` (no network, no real keys).

## Operating notes

- Tests: CI runs them (`.github/workflows/test.yml`). From `app/`: `python -m unittest test_pr_review` followed by every other `test_*.py` module (test_pr_review first: it sets the environment the others rely on). From `tools/ci/`: `python -m unittest test_checks test_cli_contract test_setup_sh test_runner_entrypoint test_live_test test_deploy_sh`. Lint: `python -W error -m compileall -q app tools`, `python -m pyflakes app tools`, `python tools/ci/checks.py`.
- Update: sync the whole `app/` directory, including `app/frontend/`, and `docker compose restart pr-review` (`app/` is mounted read-only into the container).
- `tools/deploy.sh` does that for `origin/main`. `DEPLOY_HOST`, `DEPLOY_KEY` and `DEPLOY_DIR` override the server, SSH key and install folder it defaults to. It ships only `app/`: changes to Compose files, `.env` or the image are applied on the server by hand. Before it replaces anything it runs the new code's isolation check inside the live container and stops, with nothing changed, when that code would review from the diff only or refuse reviews (see Reviewer isolation) or when the check cannot run; `DEPLOY_SKIP_ISOLATION_CHECK=1` skips the check. It runs `sudo -n docker exec`, `sudo -n tar`, `sudo -n docker compose restart`, `sudo -n docker logs` and `sudo -n docker ps`, so the deploy login needs passwordless sudo for those; if that login can run every command without a password, whoever holds the key is root on the server. Use a dedicated key and limit the sudo rule to those commands.
- The `/checkouts` folder and the pinned Claude Code version (`claude-code.version`) are part of the image: after pulling a change to the `Dockerfile` or Compose files, rebuild using the same deployment overrides. Old `/work/checkouts` contents are preserved; see [checkout storage deployment](docs/checkout-storage.md).
- Reviews fail with HTTP 403: the token is missing a permission (diff download needs Contents read).
- A repository that cannot be listed (wrong name, missing permission) is named in a banner; the other repositories still load.
- Dashboard says "GitHub quota used up": the hourly quota of the token is spent (often by other tools on the same account). Nothing is lost: it resumes at the time shown. A GitHub App installation token (separate quota, 5000 an hour per installation and more for large organisations) would stop sharing it with other tools.
- The CI column uses check runs when readable and Actions runs otherwise; CI that runs on another repository is not visible.
- Fine-grained tokens expire; permissions can be edited on GitHub without changing the token value.
- Data lives in the `pr-review-work` volume: `reviews/`, `history/` (replaced reviews), `commands/`, `notes/`, `feedback.jsonl`, `grades.jsonl`, `settings.json`, `logs/errors.jsonl`, `logs/resolved.json`.

## CI runner

Every job runs on a self-hosted GitHub Actions runner: `lint` and `test` on one on the same VPS (`deploy/gh-runner/`, label `pr-review-vps`), `image` and `build-context` on a Windows machine with Docker (label `pr-review-win`, set up outside this repository). The VPS runner is its own container, 1.5 CPUs, 2 GB, no Docker socket, no host mounts, no capabilities. Only use it for this private repo; never for public repos or fork PRs. The workflow enforces the fork part: every job skips pull requests from forks. No job fails in their place and GitHub counts a skipped job as passed, so a green fork PR has not been tested. Also, `tools/ci/checks.py` fails when a job on a self-hosted runner lacks that guard or the workflow uses `pull_request_target`. Keep the repository setting Actions > General > Fork pull request workflows on "Require approval for all outside collaborators" or off, and keep the runner in a runner group limited to this repository. To register again: get a token with `gh api -X POST repos/example-org/PR-Review-System/actions/runners/registration-token`, put `RUNNER_URL`, `RUNNER_TOKEN`, `RUNNER_NAME`, `RUNNER_LABELS` in `.env` next to the compose file, run `docker compose up -d --build`, then delete the token line and run `docker compose up -d` again so the container no longer holds it. Jobs do not get the token, but `config.sh` takes it on its command line, so anyone who can list processes on the VPS can read it while it registers. The registration is kept in the `state` volume (its three files are saved one by one, `.runner` last), so restarts do not need a token. If a save was interrupted, the container stops with a message naming the missing files; put a fresh token in `.env` and restart to register again, or set `RUNNER_REREGISTER=1` with a fresh token to replace a complete registration (remove both lines afterwards).

**What the runners do not protect against.** Anyone with write access to the repository can run any code on both runners by pushing a branch whose workflow says so; the fork guard and `checks.py` are in the files that branch can change. Both runners are persistent: the workspace, files in the runner account, Docker images and containers on the Windows machine, and on the VPS the `work` volume and the runner registration are still there for later jobs, including jobs of `main`. A job on the Windows machine can use Docker, so assume it can reach whatever that machine can. Give write access only to people you would give those machines to. To close it, use GitHub-hosted runners or ephemeral ones that are rebuilt after every job, and protect `main` so that changes to `.github/` need review.

**What CI checks** (`.github/workflows/test.yml`): `lint` runs compile with warnings as errors, pyflakes, and `tools/ci/checks.py` (2500-line cap on source files (warning only), token-shaped secrets in tracked files, the fork guard on self-hosted jobs, outside actions pinned to a commit, the Claude Code pin in the `Dockerfile`, `node --check` on the assembled dashboard scripts). `test` runs every `app/test_*.py` under coverage over the whole `app/` folder, so a module no test imports counts as 0% (the build fails below the `fail_under` value in `.coveragerc`; raise it when coverage rises) and the tests for the CI checks, `tools/ops/setup.sh`, the runner entrypoint and `tools/live_test.py`. `build-context` (self-hosted Windows) fails if a credential file such as `secrets/*` or `.env` reaches the Docker build context of the app image or the runner image (both `.dockerignore` files allow only what the Dockerfile copies). `image` (self-hosted Windows, persistent) builds the runtime image, fails unless the installed Claude Code is the version in `claude-code.version`, and runs `tools/ci/cli_contract.py` in it: the real `run_claude` starts the installed CLI against a local stand-in for the Messages API (no login, no model, no network) that asks for fixed tool calls, and the check fails if the CLI offers a tool other than Read, Grep and Glob, answers a read of a denied path (service secrets, another review's checkout) with its content, runs an unknown tool, fails an allowed read, or if its stream-json result is not parsed back into the text. To change the CLI version, edit that file, rebuild, and run `tools/sandbox_test.py` (needs the login; it is the model-driven smoke test of the deny list) and `tools/live_test.py` in the new image before deploying it. Run them yourself as listed under Operating notes (Tests).


### Dashboard development

- `app/page.html` lists the HTML partials, stylesheets and scripts in display and load order. Edit the feature files under `app/frontend/views/`, `app/frontend/styles/` and `app/frontend/scripts/`.
- `app/dashboard.py` assembles those files when the server starts. Scripts share one private scope; the shell keeps their initialization order explicit. No npm install or frontend build is required.
- Use `/review/?demo=1`, or run `python app/dashboard.py > dashboard-demo.html` in Bash and open the result with `?demo=1` to preview without a server. Run `node tools/ci/page_render.js` to check the rendered dashboard.
