
# Kova design research — gateway + harness memory, skills and self-improvement

*Design doc, 2026-12-16. Canonical copy: second-brain `projects/kova-design-gateway.md`.*

Design research doc. Two jobs: **(1)** what an OpenClaw-style *gateway* means for Kova and how to build one that fits the codebase that's already there; **(2)** concrete upgrades to memory / skills / self-improvement loops, grounded in what Hermes and OpenClaw actually do — not vibes.

This builds on `docs/research/hermes-openclaw.md` and `docs/research/memory-systems.md` in the Kova repo (they're good; read them first). The catch: **those notes were written when Kova was younger, and Kova shipped a lot since.** Most of that doc's "top 10 to adopt" list is now *done* — background review (#37), nightly consolidation with ops-gates-undo-diary (#38), skills with `skill_write`, FTS5 recall over past chats, compaction, queue/steer, `ask_user`, jobs + idle heartbeat. So this doc re-audits against the current tree (main @ 84d4402) and only proposes what's actually missing. Every "Kova today" claim cites a file I read.

Everything here is design proposals unless marked *shipped*. Effort: **S** = a day or less, **M** = a few days, **L** = a week+.

---

## Part 1 — The gateway

### What "gateway" means in OpenClaw

OpenClaw's bet: one long-lived local daemon owns **all messaging surfaces**. Telegram (grammY), WhatsApp (Baileys), Slack, Discord, Signal, iMessage, WebChat all connect to the same Gateway process; incoming messages route to a session per channel with allowlists/pairing; an agent runtime underneath executes tools; skills are markdown files read as context. You talk to your agent from wherever you already talk to people.

The insight isn't "chatbots." It's that **the conversation surface and the compute are decoupled**: your agent has a home (the gateway box), and every device/app is just a wire into it. The agent can also *reach out* — reminders, cron results, proactive pings — through whichever wires you allow.

### Kova today: honest gap analysis

Kova already has the *daemon half* of a gateway. From `docs/ARCHITECTURE.md` and the source tree:

| Gateway ingredient | OpenClaw | Kova today | Gap? |
|---|---|---|---|
| Long-lived local daemon | gateway process w/ state lock | `kova serve` FastAPI on 127.0.0.1:7700, `ensure_server` auto-spawn, `autostart.py` systemd/LaunchAgent/Windows Run — survives reboots (ARCHITECTURE.md "Server", "Starting at login") | ✅ shipped |
| One session model across clients | per-channel sessions | one SQLite store; CLI/TUI/web/Electron are thin clients of the same API; a chat started anywhere shows up everywhere | ✅ shipped |
| Pairing / access control | pairing codes, allowlists, DM vs group grants | phone pairing: QR → `devices.json` (SHA-256 device tokens), capability gates (`chat`, `models:read`, `host:exec`, `memory:write`…), LAN listener with ASGI guard (ARCHITECTURE.md "Phone pairing", `pairing.py`) | 🟡 solid but **phone-only** — no *sender* identity beyond "this device" |
| Channel adapters | 20+ chat platforms | **none.** Surfaces are CLI, TUI, web/Electron app, phone-as-web-client. No Telegram/Discord/Signal bridge at all | 🔴 the gap |
| Inbound routing (who may talk) | deny-by-default allowlist, pairing codes for unknown DMs | `devices.json` per device; chats belong to whoever created them | 🟡 needs a channel-level layer |
| Outbound / proactive pings | replies + messages delivered back into the channel | reminders and jobs publish on `EventBus` → SSE `/events` → OS notification (`notify-send`/osascript) via `reminders.py`, `scheduler.py`. That's it — **a job result can't reach you when the app is closed** | 🔴 half the gap |
| Background work owned by daemon | automations in gateway process | `ReminderLoop` 15s tick, script jobs + prompt jobs + `idle_only` heartbeat (`scheduler.py` docstring) | ✅ shipped (this is genuinely good) |

So: **the compute plane exists; the wires don't.** A channel message today has to arrive as an HTTP call to the server. That's actually a *great* position — Kova doesn't need OpenClaw's 317-file gateway; it needs N thin adapters that translate "message from platform X" into `POST /chats/{id}/messages` and "event from EventBus" back into a platform send.

### Proposed architecture: `src/kova/channels/`

Fit Kova's shape: one process, plain modules, config.toml sections, SSE + routes like everything else. No new daemon, no message bus rewrite.

```
                    kova serve (existing lifespan)
                    ┌────────────────────────────────────┐
  Telegram ◀──wire──▶│ ChannelManager                     │
  Discord  ◀──wire──▶│   ├─ ChannelAdapter (protocol)    │──▶ inbound: normalize → route → Agent.run_turn
  Signal   ◀──wire──▶│   ├─ Router (sender→chat map,     │◀── outbound: EventBus subscribe → deliver
  ntfy/    ◀──wire──▶│   │    allowlist, pairing codes)  │      (reminder / job result / proactive ping)
  webhook  ◀──hook──▶│   └─ DeliveryLog                   │
                    └────────────────────────────────────┘
```

**Modules (new):**

- `src/kova/channels/base.py` — the adapter protocol. Keep it tiny: `start()`, `stop()`, `on_message(cb)`, `send(target, text, attachments=None)`, `typing(target)`, `capabilities() -> {replies, images, files, typing, edits}`. Capabilities mirror Kova's existing *capability contract* idea (`providers.offered()` in ARCHITECTURE.md) — declare what a channel carries so no client or adapter branches on platform names.
- `src/kova/channels/telegram.py`, `discord.py`, etc. — one file per platform. Telegram first: it's the easiest (long-polling Bot API, no public IP needed, files + typing for free). Signal via signal-cli daemon later; Discord via bot token. Each adapter is ~300 lines of "translate platform events ↔ Kova events." **Rule: adapters never import agent internals** — they only talk to a `ChannelRouter` and the existing server routes (or in-process equivalents). That's the OpenClaw lesson: channels are plugins around the runtime, not part of it.
- `src/kova/channels/router.py` — the routing table. A new SQLite table `channel_routes`: `(platform, account_id, peer_id) → chat_id`. Rules:
  - **Deny by default** (Hermes/OpenClaw both landed here). Unknown sender → Kova doesn't process the message; it mints a one-time pairing code (reuse the `pairing.py` code flow — 8 chars, no ambiguous glyphs, expires) and replies *"unknown sender, ask your computer: `kova channels approve telegram XKGH5N7P`."* Approved → a chat gets bound (existing chat or new one), route row written.
  - One peer = one continuous session by default (the OpenClaw model — Telegram DM survives restarts because it maps to a real chat row in the store). `/new` in the channel starts a fresh chat and rebinds, same as Hermes recommends at natural boundaries.
  - A route can carry a **channel capability set** exactly like paired phones do: a Telegram sender defaults to `chat` only — no `host:exec`, no MCP, no jobs. Approval of *tools* from Telegram goes through the existing pending-approval flow (`/chats/{id}/approvals`), which already records "what allowing it needs."
- `src/kova/channels/delivery.py` — **outbound is the killer feature.** Subscribe to `EventBus`: `reminder` events, `job` events (the scheduler already publishes outcome + 2000 chars of output, `scheduler.py:222`), and a new `ping` event type that any tool or job can emit. Deliver to the owner's bound channel with typing indicator + progress draft style (one message edited in place while a prompt job runs — OpenClaw's `progress_card` shape). Keep a `channel_deliveries` table so delivery is verifiable, not fire-and-forget (OpenClaw's UNVERIFIED-state lesson: mark delivery `confirmed/failed/unknown`, never silently retry side effects).
- New tool: `channels_message(text)` — lets the agent *proactively* ping you ("briefing done", "the build broke", "you said you'd hear about this"). Capability-gated like memory writes. This is what turns jobs from a log into staff.

**Wiring into existing code (small, not invasive):**

- `server.py` `_lifespan`: create `ChannelManager`, start enabled adapters after MCP connect; stop on shutdown next to the ReminderLoop cancel.
- `config.toml` new section:
  ```toml
  [channels]
  enabled = ["telegram"]

  [channels.telegram]
  token_env = "KOVA_TELEGRAM_TOKEN"   # never store raw in config, like MCP env rules
  owner_id = 123456789                 # bootstraps the allowlist (Hermes's first-pairing trick)
  default_chat = "owner"               # route unmapped-but-allowed peers here or to fresh chats
  ```
- Routes: `GET/POST /channels`, `GET /channels/pending` (pairing codes), `POST /channels/{route_id}`, `DELETE /channels/{route_id}` — same `_require_token` + local-only pattern as `/devices` (a paired phone may *read* channels, never manage them). CLI: `kova channels list|on|off|approve|rm`.
- TUI/web: a Channels settings section; the chat sidebar shows which chats are channel-bound (little platform glyph).

**Design decisions worth stating out loud:**

1. **In-process adapters, not a sidecar.** OpenClaw/Hermes run gateway daemons because they multiplex many platforms and users. Kova is single-user; `kova serve` *is* the gateway daemon. A crashed Telegram lib shouldn't kill chats → each adapter runs in its own task with reconnect + health line on `/health`.
2. **Channels are chat-bound, not agent-copied.** No per-channel persona logic. The bot/group machinery (`actors.py`, `group.py`) already decides *who answers*; a channel route just says *where messages come from*. A group chat bound to Telegram works through `GroupRunner.run` unchanged.
3. **Delivery ledger before delivery polish.** Edit-in-place progress drafts and typing indicators are cheap wins, but the thing that makes proactive pings trustworthy is the ledger + "job ran, delivery: confirmed" line. Build that first.
4. **Security surface is real:** an inbound channel is remote code-execution-shaped (the agent has `run_command` in work mode). Hence deny-by-default + per-channel capability gates + approvals recorded with what they grant — all three already have precedents inside Kova (`pairing.py`, permissions, pending-approval metadata). Cite them; don't invent new policy machinery.

**Build order:** Telegram adapter + router + approve flow (M) → delivery ledger + reminder/job pings (S, once routes exist) → `channels_message` tool + proactive jobs (S) → Discord/Signal adapters (M each) → webhook ingress channel for "if this then that" triggers, which `docs/research/2026-11-22-bot-ideas.md` already wanted ("file-watcher needs a watch job kind").

---

## Part 2 — Memory: what's shipped, what's still on the table

Re-audit against `memory.py`, `review.py`, ARCHITECTURE.md "Memory" section. Shipped since the old research doc: budget (8000 chars, over-budget writes *fail with the exact overflow*), add/patch/remove/list/search (no whole-note replace — Hermes's hard-won lesson), always-loaded `index` note (`memory.index_lines`, default 200), per-project and per-bot scopes with hidden folders, hybrid search (`mode="hybrid"` adds rare-word lexical signal), Obsidian mode, revisions + undo + diary for background passes, post-turn review (quote-must-appear-verbatim-in-a-user-message gate, negative-lesson regex refusal), nightly consolidation (model returns *operations* — merge/rewrite/forget — with confidence gate, evidence citations, max-loss ratio, preimages).

Honestly? The memory core is now **better than what Hermes ships** in shape (budget + ops-gates + undo covers most of OpenClaw's dreaming safety story). Remaining deltas, ranked:

### 2.1 Daily working notes layer *(design gap, M)*
OpenClaw splits `MEMORY.md` (curated, injected) from `memory/YYYY-MM-DD.md` (working layer, indexed but **not** injected; distilled nightly). Kova has the opposite imbalance: everything is curated-budget notes, and there's nowhere to dump "today I debugged X, decision was Y" without burning budget. Add a `daily/` subfolder in the memory root: search hits it like any note (so `memory_search` covers it), consolidation promotes from it, prompt never injects it raw. Cheap, and it gives review a place to write *observations* that aren't yet facts — the staging half of dreaming.

### 2.2 A user-profile scope, separate from environment facts *(design gap, S)*
Kova's scopes are global / project / bot. Hermes and OpenClaw both split **user** (who you are: style, preferences, relationships) from **environment** (facts about machines/projects). The router rule matters: "preferences about a kind of work → skill content; facts that apply to every session → memory; who the user is → profile." Add `memory.user` scope flag on notes (frontmatter `scope: user`) — no new folder needed — and give the prompt two headers ("about the user" / "environment") so review's routing rule has somewhere to send things. This also matches how a well-kept personal vault is organized anyway (`about-<user>/` vs `projects/`+`lessons/`).

### 2.3 Semantic recall, optionally *(code, M)*
Search is keyword+lexical-hybrid; no embeddings (confirmed: memory-systems.md found zero vector refs, and current `memory.py` search is still scoring-based). Fine for a small store — but the failure mode "user references it by a different word than any note contains" never heals. OpenClaw's answer: hybrid FTS5+vector with MMR diversity, **degrading gracefully** (timed-out vector search returns keyword hits with a partial-results warning — steal that degradation shape). Kova version: optional `[memory] embeddings = "local"` using the local model server it already knows how to talk to (`ModelClient`), SQLite `sqlite-vec` or even a numpy blob file. Keyword stays the floor; vectors only re-rank. **Do this after 2.1–2.2**, because semantic search over an unstructured pile helps less than over layered notes.

### 2.4 Pre-compaction memory flush *(code, S)*
`compact.py` summarizes older turns and throws them away. OpenClaw flushes durable facts to disk *before* summarizing (memory-systems.md §2.4; Hermes does the same). Kova's consolidation is nightly, so a fact said at 23:00 that gets compacted away at 23:40 waits until 03:00 — or dies if review is off (it defaults **off**, CONFIG.md). Add one hook in `compact()`: before summarizing, run the same narrow "anything here worth a note?" question from `review.py` over the to-be-summarized slice. ~20 lines reusing existing machinery.

### 2.5 Make review default-on with a cheap-model path *(design + code, S)*
Review exists but `memory.review = false` by default (CONFIG.md). Both reference projects found the same thing: the loop is *the* differentiator, and defaults matter more than features. Hermes defers background reviews on local GPUs until idle — Kova's jobs already have an `idle_only` flag (`scheduler.py`), so gate review turns the same way. Ship `review = true` default with `consolidate` off, and document "reviews wait for an idle machine" as the local-model story.

### 2.6 Vault-as-brain: finish the Obsidian loop *(design, S)*
Kova has Obsidian mode (reads whole vault, writes to `<vault>/Kova/`) — that's the vault-as-brain pattern from Hermes/Hermes-style setups where `index.md` is injected and topic notes open on demand. Kova already injects its own index note. Missing piece: **when the root *is* a vault, let the index be any note** (`[memory] index_note = "path"` instead of hardcoded slug `index`) and add an OpenClaw-style import path (`kova memory import-hermes USER.md` / codex memories) so migration day is one command. Cheap goodwill for every harness hopper — which, let's be honest, is the target user.

---

## Part 3 — Skills: the half of self-improvement that didn't get built

Current state (`skills.py`, `tools/skills.py`, EXTENSIONS.md): skills are Markdown + frontmatter; one-line descriptions always in the prompt (≤240 chars each, whole block ≤4000), bodies loaded on demand via `skill_load` — progressive disclosure, done. Kova writes learned skills to `skills/Kova/`; catalog/plugin/yours origins; `skill_write`/`skill_remove`; plugin skills read-only. This is Hermes-shape and it works.

What's missing is the **loop around** the skills:

### 3.1 Background skill review *(the big one, M)*
`review.py` reviews **memory only**. OpenClaw's self-learning explicitly forks after a session and asks "should a skill be saved/patched?" with a whitelist where `skill_workshop` is the *only* mutator; Hermes does the same (nudge every ~10 turns, separate memory/skill prompts). Kova has the fork machinery, the gates, the revision log — extend it:

- Same turn counter (`memory.review_every = 12`), second prompt: *"Be active — most sessions produce at least one small skill update. A pass that does nothing is a missed learning opportunity."*
- **Trigger refinement worth stealing from OpenClaw:** also review immediately after any turn that *loaded* a skill — a skill that just helped or hurt gets a fresh look while the evidence is in context. Kova knows which skills were loaded (the turn's tool calls); that trigger is nearly free.
- Same do-not-capture list as memory: environment-dependent failures, negative tool claims, transient errors that resolved, one-off narratives, unresolved guesses dressed up as procedure. And the routing rule both projects agree on: **facts → memory, procedures → skills, single-codebase knowledge → that repo's AGENTS.md/KOVA.md** (Kova already injects those — `project_instructions.py`).

### 3.2 Skill patch + version history + undo *(code, S–M)*
`skill_write` today is save-by-name (whole body). Memory learned this lesson the hard way (Hermes deleted `replace`, kept `patch`; OpenClaw's workshop saves the previous version first and every change says "say 'undo'"). For skills:

- Add `old_text→new_text` patch op to `skill_write` (or a sibling tool). Whole-body rewrite is how a model eats a skill it was fixing.
- Record preimages in the existing `memory_revisions` table (rename conceptually to "revisions" — skills and notes both) so `/memory undo` already covers skill undos. Announcement line: *"💾 Learned: updated deploy-staging (tightened rollback step). Say undo to revert."* — copy OpenClaw verbatim, it's perfect.
- Archive instead of delete: `skill_remove` moves to `skills/Kova/.archive/` (never deletes), like both projects.

### 3.3 Curator: usage tracking + stale/archive *(code, M)*
Hermes's curator is the garbage collector nobody thinks about until it exists: usage counters on skills (loaded = used), `stale` after 14d unused, archive after 30d, **never delete**, skip pinned skills and anything a scheduled job references (Kova jobs can attach skills conceptually — check when routines land per ARCHITECTURE.md bots section). Inactivity-triggered, not cron: run on server start + weekly consolidation pass. Deterministic phase only at first; LLM umbrella-merge phase (`absorbed_into`) later. This is also the answer to the 4000-char prompt-block ceiling — when skills outgrow it, the block should be *ranked by recent usage*, not first-alphabetical, and the overflow told to the model ("N more skills; skill_list shows all").

### 3.4 `/learn <source>` *(code, S)*
The cheapest self-improvement primitive in Hermes: point it at a folder/URL/PDF/"the workflow you just walked through" and the *live agent* authors the skill with its normal tools — no ingestion engine. Kova has the agent, the tools, the skills store; `/learn` is a prompt template + existing plumbing. Re-running on the same topic folds into the existing skill (say so in the template).

### 3.5 Skill references/ *(design, deferred)*
Hermes/OpenClaw split big skills: lean SKILL.md + `references/*.md` loaded on demand (`skill_view(name, path)`). Only worth it once Kova skills get long — note the shape now (allow one sibling file per skill later), don't build it yet.

---

## Part 4 — Self-improvement loops: the capture discipline

The parts above are mechanisms. This section is the *behavior* — and the second brain is the best real-world case study, because it failed and got fixed in a way that generalizes.

**What the vault taught (from `lessons/brain-sync.md`):** sync was never broken — an `on_session_end` hook git-committed the vault every session since day one. The failure was **behavioral**: facts weren't being *written*, so the hook had nothing to commit. Empty vault → empty commit → "nothing saved." The fix wasn't more plumbing; it was a capture rule: *durable fact → note + index line, same turn.*

Three rules Kova should adopt as product behavior, not just prompt text:

1. **Capture at the moment of use, not at review time.** Review (12-turn cadence) is the safety net, not the mechanism. The system prompt's memory guidance should carry Hermes's routing block: procedure-tied-to-a-kind-of-work → skill; every-session fact → memory; user trait → profile scope; and the grounding rule ("save only facts you can point to in a user message or tool result — never infer traits from tone"). Kova's review fork already enforces quote-verbatim; the *foreground* prompt should teach the same discipline so review catches less.
2. **A deliverable ≠ done.** When a session produced something real (a fixed script, a deployed thing, a worked-out procedure), the loop isn't over until the *procedure* is captured — that's the skill_write moment, and it should fire while steps are still in context, not 12 turns later. OpenClaw's foreground rule: "save a procedure after hard multi-step work."
3. **Hooks equivalent of `on_session_end`.** Kova has no lifecycle hook system (plugins add skills/commands/MCP/rules — nothing fires on session end). The vault pattern says: whatever durable state exists (memory, skill drafts, checkpoint summaries, job learnings) should get a **git-sync / backup sweep at session end**, automatically. Cheap version for Kova: on server shutdown + on chat close-after-idle, run `kova export`-style memory snapshot or git-commit the memory root if it's a repo (Obsidian mode already implies a vault; many users will git it). This also makes the "what got learned today" question answerable from `git log`.

**Review cadence shape (proposed):** turn-count trigger (every 12 user turns, shipped) + skill-load trigger (§3.1) + idle-gating for local GPUs (ship) + a **weekly digest**: once a week, one line into the diary and — if channels exist (Part 1) — a proactive ping: *"This week I learned 2 skills, updated 4 notes, consolidated 1. Say 'diary' to see."* The weekly-review skill already ships in the catalog (EXTENSIONS.md); a job + delivery channel makes it real instead of aspirational.

---

## Part 5 — Skydive-inspired ideas *(future / inspiration)*

ChatGPT Skydive (announced 2026-12-14): computer-use that streams **live video + audio tokens** into the model instead of the screenshot→act→screenshot loop; 17x faster action response; voice-first with mid-session text switch; model can draw on a screen overlay; nothing retained.

What transfers to Kova, local-first:

- **Streaming perception over polling.** The screenshot loop is why computer-use agents feel like slide shows. Kova's analog today isn't computer use but *files/web*: `read_file` returns 100KB snapshots. The transferable idea is a **continuous observation channel**: an adapter (or MCP server) that feeds a live-ish stream — clipboard changes, file-watch events, a screen region as low-fps frames for a vision model — into the agent's context between turns, not only on tool call. Kova's job system + `idle_only` heartbeat is already "agent notices things on its own"; perception adapters would be what it notices *with*.
- **Overlay annotations.** Skydive's model draws on the user's screen. Kova already owns an always-on-top frameless Electron overlay (Quick ask, #71 — ARCHITECTURE.md). That window is the natural home for a *lightweight* annotation layer: agent highlights/pins a region of whatever you're working on, no full computer-use required. Design-wise this is one feature away from what ships today.
- **Never-store as a privacy feature.** Skydive retains no video/audio. Kova's incognito mode (RAM-only SQLite, no logs — ARCHITECTURE.md) is the same instinct; a "screen/observation mode" should inherit it: observations live in the turn, never on disk, and the memory admission rule already excludes non-interactive sessions from learning — extend that exclusion list to observation streams so recalled context can't be relearned (OpenClaw's dreaming defense, one more time).
- **Voice-first switchable.** Kova has STT (`[voice] stt`) and TTS. The Skydive move is voice as the *primary* loop with text as fallback, mid-session — mostly a client concern (quick-ask overlay + push-to-talk), noted here so it doesn't get forgotten when channels land.

None of this is near-term. It's listed because "the harness that streams perception and annotates your screen, on your machine, keeping nothing" is the pitch that makes Kova's local-first story legible in 2027.

---

## Part 6 — Prioritized shortlist

Ranked by value × fit ÷ effort. D = design decision (write it down, argue it), C = code.

| # | Thing | Part | Type | Effort | Why here |
|---|---|---|---|---|---|
| 1 | **Skill patch op + preimage revisions + undo + archive-not-delete** | 3.2 | C | S | Cheapest loop-closure; reuses `memory_revisions`; fixes the eat-the-skill failure mode before skills matter |
| 2 | **Background skill review** (same fork, second prompt, skill-load trigger) | 3.1, 4 | C | M | The actual self-improvement gap; all machinery exists in `review.py` |
| 3 | **Daily notes layer + pre-compaction flush + review default-on** | 2.1, 2.4, 2.5 | D+C | S–M | Memory quality compounders; ~small diffs each |
| 4 | **Telegram channel adapter + router + deny-by-default pairing** | 1 | C | M | The gateway MVP; phone-pairing code reuse makes it smaller than it looks |
| 5 | **Outbound delivery: EventBus → channel pings + ledger + `channels_message` tool** | 1 | C | S (after #4) | Turns jobs/reminders from a log into staff — the "feels alive" feature |
| 6 | **User-profile scope + routing rules in prompt guidance** | 2.2, 4 | D+S | S | Prevents memory-note rot; free once decided |
| 7 | **Curator: usage counters, stale/archive, ranked skills block** | 3.3 | C | M | Garbage collection for #1–2's output; also fixes prompt-block ceiling |
| 8 | **`/learn <source>`** | 3.4 | C | S | Prompt template + existing tools; high demo value |
| 9 | **Session-end capture hook (memory git-snapshot / export sweep)** | 4 | C | S | The brain-sync lesson as product behavior |
| 10 | **Optional local embeddings for recall (graceful-degrade shape)** | 2.3 | C | M | Do after layered memory exists |
| 11 | Discord/Signal adapters, webhook ingress channel | 1 | C | M each | Channels breadth once #4–5 prove the shape |
| 12 | Memory import (Hermes/Codex one-command) + custom index note | 2.6 | C | S | Migration-day goodwill |
| — | Skydive-ish: observation streams, overlay annotations on Quick ask | 5 | D | L+ | Inspiration section; revisit when channels + heartbeat mature |

**Sequencing note:** 1→3 are pure harness quality (do them regardless of gateway). The gateway (#4–5) is the identity shift — Kova stops being "an app with a server" and becomes "a daemon you talk to from everywhere." If only one thing ships this quarter, ship #4+#5 together: an adapter without delivery is a chatbot, and delivery without an adapter is a log file.

**What NOT to copy** (from hermes-openclaw.md Part C, still true): OpenClaw's multi-user profiles/access groups (Kova is single-user), Hermes's toolset-per-platform gating matrix (Kova's mode+capability system already covers it), execution-approval argv-hash binding depth (adopt the cheap version later), and any second process — `kova serve` is the gateway.

---

## Sources

- Kova repo @ 84d4402: `docs/ARCHITECTURE.md`, `docs/CONFIG.md`, `docs/EXTENSIONS.md`, `AGENTS.md`, `src/kova/{memory,review,skills,scheduler,compact,agent}.py`, `src/kova/tools/{skills,memory,sessions,jobs,core}.py`
- Kova repo prior research: `docs/research/hermes-openclaw.md`, `docs/research/memory-systems.md`, `docs/research/2026-11-22-bot-ideas.md`, `docs/research/cursor-t3-herdr.md`
- OpenClaw docs: docs.openclaw.ai /concepts/architecture, /concepts/memory, /concepts/dreaming (via hermes-openclaw.md verified copies)
- ChatGPT Skydive: openai.com/index/meet-skydive (announced 2026-12-14)
- Second brain: `lessons/brain-sync.md`, `meta/conventions.md`, `projects/kova.md`