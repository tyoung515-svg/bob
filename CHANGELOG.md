# Changelog

All notable changes to BoB are documented here. This project adheres to
[Semantic Versioning](https://semver.org/) once it reaches 1.0.

## [0.99.2]

A source release. The ready-made Windows installer on the Releases page is still 0.99.1, and
there is no ready-made phone app yet. The Windows installer of 0.99.2 has not been tested.

### Update of 31 December 2026

**New**

- **What a reply changed.** Under a Builder reply stands "3 files changed", with **See
  changes**, **Undo** and **Bring it back**, and "Go back, keep my files" for the chat. Undo
  takes back what that reply changed, also what a script moved or deleted, and leaves what
  you changed since. It works on the PC app and on a phone that may approve.
- **Fewer questions in Auto.** Commands that stay inside the project and use no internet run
  without a card. New Builder chats start in Auto; Settings, Approvals changes that to "Ask
  first". Old chats keep their mode. The commits of one reply ask at most once; commands that destroy
  history ask every time.
- **Better tools for code.** Edits answer with new syntax errors, or with the nearest lines when
  the text was not found; one step can hold several edits, replace all, or move a file. The
  Builder's workspace has Python, pytest, ruff, Node, npm, the TypeScript compiler, ripgrep and
  a C compiler. An `AGENTS.md` in a project is read with every reply.
- **Work on your PC over a server connection**, on Linux and Windows. Off until you switch it
  on in Settings, This PC. You choose a start folder, further folders, and Ask, Auto or Yolo.
  A phone that may approve can answer for the PC.
- **Pages, small apps and websites open in Bob**, on the PC and on the phone. Programs on the
  PC can be opened by name, and files moved or put in the Recycle Bin with one approval.
- **An outside agent's door with a map.** `bob_map` is the first call: who you are, what you
  may do, what runs, what waits. Fewer, clearer tools for runs; the old names still answer.
- **Model lists that stay current.** Bob reads which Claude and GPT models your sign-ins offer,
  and newer Claude Code or Codex programs can be installed without a new Bob.
- **Notebook and priorities.** Agents list, search and correct notes by category and date, and
  projects have a priority.
- **Bob can prepare changes to his own program.** The guide and the approval card for it are in this
  tree. The workshop program for it (`bob-self`) is still tied to one installation and is
  not included.

**Repaired**

- Several lanes starting at once no longer block each other in the database.
- Phones can answer the Builder's cards. Renaming a file on the PC renames it, instead of
  making a folder with the new name.
- Answers from PC tools reach the model without their signed envelope, which saves room in
  long chats. The stored record keeps everything.

**Known limits of this update**

- A link that a command makes or deletes is not in the list of changes.
- "Bring it back" is not offered for changes in folders on a PC, and what a command changed there is only
  named.
- Seen once in random play: after Undo, a partial "Bring it back" and Undo again, one of Bob's own
  lines stayed in a file.
- The update was not built or tried on Windows.
- An update of the packaged runtime can cut off a reply that starts in its last minute.

### First source release of 29 December 2026

**New**

- **Phone and tablet app** (`bob-android/`) for Android 12 or later: Today, Board, Chats, Needs
  you and Explore, reminders, sharing text to Bob, and saved copies for reading without a
  connection. It has sample data for looking around without a BoB. Build it from source; see
  `bob-android/README.md`.
- **Phone link** (`bobclaw-phone/`). In the packaged runtime every lane gets a small service
  that lets paired phones in over an encrypted peer-to-peer connection. You do not have to
  open a port on the router or make an account. Unlike the rest of BoB, the service listens
  on all network interfaces (UDP); `SECURITY.md` says how to switch it off. You connect a
  phone by scanning a code and comparing four digits, choose whether it may approve or only
  chat, and can remove it at any time.
- **One calendar, task list, project board and Library for all devices.** They are kept on
  the server and shared by the desktop app, the phone and the agents, with a history and
  Undo. Work data that an earlier version kept in the desktop app can be moved in.
- **Reminders** on calendar entries, on connected phones and on the PC while the app is open.
- **A look you can change**: theme, colours, fonts, sizes, layout, names, your own pages,
  tiles and buttons, and custom CSS for experts. Change it by hand or ask an agent. Every
  change can be undone, and decision cards are drawn where custom styles cannot reach.
- **Replies belong to the server.** They carry on when you close an app, as long as BoB itself
  keeps running, and show up live on every device. You can write the next message while BoB
  works, and stop a reply from any device.
- **Needs you, rewritten.** Each request says in plain words what will happen, with the
  details one step away. A request that nobody answers is parked: the agent stops waiting
  and carries on when you have decided.
- **Waking.** The Assistant can set a timer and come back to a conversation later, and a
  finished workflow run wakes the conversation that started it.
- **A model for each agent**, and an **Effort** choice for models that support it. Slash
  commands such as `/model` and `/effort` work in the desktop app and on the phone.
- **Telegram and Discord** links in the packaged runtime, each with your own bot. A link can
  be for reading only or may also take your decisions. Text only, in private messages.
- **Local page** in the desktop app: finds llama.cpp, Ollama, LM Studio and similar engines
  and the models on your disks, starts and stops them, measures their speed, and on Windows
  can offer them to BoB.
- **Agents can do more**: up to four helpers at once, written skills that they can save and use again,
  exact tools for sums, units and dates, and long chats that keep working when they
  outgrow the model's window.
- **PC access** has search, edits shown as a before-and-after card, and reading of long
  files in pages.
- **A linked BoB server** (`bob-link`): lets the agents of one lane use chosen tools of
  another BoB.

**Changed**

- `portal/shell` and `bob-android` replace `bobclaw-app`, which stays in the tree for reference
  only.
- The desktop app keeps **Running** and **Local** under **More** in the recommended look.
- An owner session, which allows approvals and settings, now lasts 12 hours instead of five
  minutes. `BOB_OWNER_SESSION_SECONDS` sets another time. Lock and Log out end it at once.
- The default limits for replies and tool use are higher, and each one is listed with
  its current value.
- The database has 17 new migrations. See `UPGRADE.md`.

**Known limits**

- Workflows are still a preview: a run may stop before it finishes, and its builders work one
  at a time.
- Agent work in the calendar waits for **Run now**. It does not start by itself.
- The phone app needs the packaged runtime. The plain install from source has no phone link.
- The phone app cannot send photos, voice or files, has no Memory page, and does not update itself.
- A reminder ringing on a physical phone has not been confirmed by a person yet.
- There is no iPhone app.

## [0.99.1]

The Windows app preview. Curated public cut from the development line.

**New**

- **Windows installer and desktop app** (`portal/`). The installer carries BoB's
  runtime and sets it up in its own WSL 2 distribution; Docker Desktop is not needed
  on this route. First-run setup creates your lane, enrolls an authenticator and can
  install a local embedder.
- **Seven agents** in the app: Assistant, Planner, Researcher, Builder, Reviewer,
  Fixer and Orchestrator, with several conversations open at once and a provider and
  model chosen per conversation.
- **Sign-in from inside the app** for ChatGPT and Claude subscriptions, and API keys
  for OpenAI, Anthropic, DeepSeek, Google, GLM, Kimi and Qwen. `COMPLIANCE.md` says
  exactly how each route works, including what the installer bundles.
- **Builder with approvals.** You set how freely it works: Suggest, Approve or Auto,
  plus a time-limited mode with no questions that has to be confirmed. Its work runs in
  an isolated worker whose network access is limited to an allowlist, and reaching into
  the Windows PC needs a grant from you first.
- **Lanes.** One person's login, conversations, memory, workspace and sign-ins, kept
  apart from other lanes on the same install.
- **Library, Tasks, Projects and Memory screens.** The Library holds the apps,
  workflows and tools you keep. Workflows and unattended runs are a **preview**: a run
  may stop before it finishes.
- **Runtime image** (`deploy/runtime/`): core, gateway, broker, workers, Postgres,
  Redis, Qdrant and the embedder server as one WSL distribution, with in-place update
  from the app, a backup before each update and a return to the previous runtime if
  an update fails.
- **Install from source that reaches sign-in.** `scripts/install-from-source.sh`
  installs BoB on a fresh Ubuntu 24.04 server, with native datastores or with Docker
  for the datastores, and checks each step up to a first sign-in. `scripts/migrate.py`
  applies `init.sql` and every migration with the same journal the runtime image uses.

**Changed**

- `AGENTS-SETUP.md` and `UPGRADE.md` are rewritten for the current tree. The guide for
  the earlier host-process Windows setup is gone, and `install-bob.ps1` now points to
  the installer.
- Deployment settings no longer have built-in defaults. `BOB_FAMILY_ROOT`,
  `BOB_DEFAULT_OWNER`, `BOB_MEMORY_OWNERS`, the lane settings and the broker's token
  file must be set by whoever deploys; `.secrets/bobclaw.env.example` lists them.
- The database has no fallback password. `POSTGRES_URL` and `POSTGRES_PASSWORD` must
  be set, and `docker-compose.yml` refuses to start Postgres without one.
- The gateway reads the login password from `BOBCLAW_PASSWORD`.
  `BOBCLAW_PASSWORD_HASH` is not read.
- `COMPLIANCE.md` is rewritten: the installer bundles the Codex CLI and Claude Code,
  and ChatGPT-subscription turns go directly to OpenAI's Codex service.

**Known limits**

- Workflows are a preview, and work you put on the calendar does not start by itself.
- On a Windows PC, BoB runs while the desktop app is open.
- The installer is not signed, so Windows asks before running it.
- A from-source install has one lane and no isolated workers, subscription sign-in or
  in-app recovery; those are provisioned by the runtime image only.
- The earlier Kotlin app in `bobclaw-app/` does not work with this release.

## [0.99.0]

The memory + bridge release. Curated public cut from the development line.

- **Memory writer (W3)**: T0 verbatim projection (zero-LLM by default), completion
  ledger keyed on content/task/prompt hash, derived→source pointers, single-writer
  OS-level write fence with federation registration. T1/T2/T3 stay OFF pending eval.
- **OpenAI-compatible bridge**: loopback-only front (`tools/bob_bridge.py`) exposing
  `bob` / `bob-<face>` models over `/v1/chat/completions` and `/v1/responses`, so
  external CLIs (Hermes, Codex, Kimi) can drive BoB's engine with memory intact.
- **bobclaw-tui**: terminal cockpit (chat, health, conversations, monitoring).
- **bobclaw-telegram**: Telegram bot front door, phase 3A pilot (allowlist-gated).
- **Research forest**: seed programs, observers, epochs, fork proposals; watch
  digest; scout stack-audit. See `bobclaw-core/core/forest/`.
- **Retired**: the `zvec` embedded vector store and `core/lks` (superseded by the
  read-down `lks_adapter`); per-service `requirements.lock` files (requirements.txt
  is the dependency source of truth).

## [0.98.1]

The cockpit release: the desktop app graduates from a chat client to a live
operations console — watch a council deliberate in real time, pick models in
plain language, ask Bob about the screen you're on, and walk your memory as a
3D graph. Upgrading from 0.98? Follow **[`UPGRADE.md`](UPGRADE.md)** — no
datastore or embedder changes this time; the notes are short.

### Added
- **Live Council Theater.** A council-shaped chat turn can opt in to
  `emit_events` on the start-turn frame; the gateway relays per-seat frames
  (seat starts, positions, synthesis) to the app's Council screen as they
  happen. Absent the opt-in, a council turn is byte-identical to 0.98.
- **Chat model/backend picker.** Pick the face/backend for a conversation from
  the chat header, with plain-language display names — every face now carries
  `display_name` / `blurb` (and, where applicable, a Simple-mode
  `simple_slot`) alongside its technical id.
- **Ask-Bob helper bubble.** A screen-aware helper: it can attach a snapshot of
  the screen you're viewing as an additive system card (`PAGE_CONTEXT_ENABLED`,
  code default **off**; with the flag off the assembled prompt is byte-identical
  no matter what a client sends). Surfaces memory and teams, and can propose
  guardrailed team edits — applying a composition change stays an explicit,
  reviewed action.
- **3D memory graph.** A Memory screen renders facts, source conversations, and
  knn/provenance edges as an interactive 3D graph (`GET /api/memory/graph` on
  core, proxied by the gateway; bundled `three.js` + `3d-force-graph` with
  their licenses under `desktopApp/.../resources/memory_graph/`).
- **Actions registry + `GET /capabilities`.** One static registry of app
  actions (id, params schema, risk, undo hint) served through a new gateway
  `/capabilities` endpoint that composes faces + backends + models + actions
  into a single capability payload for the client. Voice is a **seam only** —
  the intent mapping exists, but no STT/TTS engine ships.
- **Approvals in the app.** An Approvals screen with plain-language approval
  literacy (what each kind is, what approving does). Proposal-only kinds are
  modeled ahead of their engines — research-forest proposals appear in the
  metadata but no forest engine ships in this release.
- **Scheduled-fires surface.** The profile scheduler's upcoming fires render as
  a dashboard tile (cron → next-fire computation client-side).
- **Council synthesis robustness.** A synthesis-stage timeout now finalizes
  with the seats it has and always emits a terminal frame — a council turn can
  no longer end frameless on a slow synth.
- **Internal telemetry substrate** (`core/telemetry`): flight ids + structured
  event emission, used by the council theater relay. Default-off; no external
  emission.
- **Memory smoke-rail guard tests.** The write-capable memory-smoke isolation
  helpers get their own regression tests (explicit-truthy `MEMORY_TEST_ALLOW_6333`
  opt-in — `"0"` no longer permits the shared port; honest collection
  snapshots that raise instead of false-passing empty; teardown residue
  assertion).

### Changed
- **Desktop app overhauled.** New navigation, settings panels, experience
  calibration, per-screen polish; the stale KPI dashboard tiles
  (build-sessions / spend / tests / tokens / workers-in-flight) are removed.
- **Fail-safe memory default:** `MEMORY_QDRANT_URL` (and the bootstrap default)
  now defaults to `http://localhost:6353` — the port this repo's compose
  actually publishes — instead of `:6333`. Enabling memory without an explicit
  URL can no longer write to an unrelated Qdrant that happens to be on the
  well-known port. If you run Qdrant on `:6333` deliberately, set
  `MEMORY_QDRANT_URL` explicitly (see UPGRADE.md).
- **Qdrant healthcheck** matches ` 200 ` on the HTTP status line only — a
  response body can no longer false-pass the probe.
- **`run_baseline_tests.ps1`** captures true exit codes (a suite that fails to
  launch reports 127, never inherits the prior suite's success) and checks for
  `gradlew.bat` before invoking it.

### Fixed
- **strings.xml literal-backslash rendering** — five UI strings rendered `\n`
  literally instead of breaking lines.
- **CI (carried forward from the 0.98.0 tag):** committed the `gradlew` exec
  bit (Linux runners), normalized POSIX `TimeoutExpired` bytes in the harness
  sandbox ("never raises" contract held str), and made the ubuntu python leg
  advisory — Windows remains the supported platform.

### Known limitations
- The Council Theater needs a council-shaped turn (council face or profile)
  plus the `emit_events` opt-in; plain chat turns stream as before.
- Voice: intent seam only; no speech engine ships.
- Research-forest approval kinds are modeled in the app and gateway metadata,
  but the research-forest engine is not part of the public release.
- The zvec ANN rescoring tier and the parser hard cap that 0.98's notes planned
  for v0.99 are **not** in this patch-scoped release (zvec stays experimental;
  Qdrant remains the recommended default). Both stay on the v0.99 track.

## [0.98.0]

The memory-hardening release: a single-writer write fence around every memory
store, an honest provider/embedder seam, an experimental zero-Docker vector
store, and a measured (not vibes) retrieval baseline. Upgrading from 0.97?
Follow **[`UPGRADE.md`](UPGRADE.md)** — this release changes the default
embedder and the compose project naming.

### Added
- **Single-writer memory write fence (OS-level, fail-closed).** Every BoB memory
  writer must hold a family-scoped lock — one lock per vector-store service +
  collection family, spanning all vector dimensions, so an embedder/dimension
  migration cannot split the fence. `MEMORY_ENABLED=true` with no armed fence
  refuses to boot; a second writer degrades to **read-only with honest health**
  (HTTP 423 `memory_write_locked` on write routes) instead of corrupting the
  store; a permission problem (EACCES on the lock dir) reports as a permission
  problem, never as a lying-healthy state.
- **Experimental zero-Docker vector store (opt-in).** The `zvec` embedded store
  runs as a supervised child process owned by core (crash → clean provider
  error, next call restarts it; kill-based reclaim is bounded and measured).
  Opt in via `config/memory_stores.toml` + `pip install zvec==0.5.1`; Docker
  Qdrant remains the fresh-install default. Without the `zvec` package the
  zvec test surface skips with an explicit reason.
- **BobLKS: a local corpus instance over the memory substrate.** `ingest()` /
  `retrieve()` over your own documents through the same fence, fingerprint, and
  provider seams as agent memory (single local instance; read-capable when
  write-locked).
- **Asymmetric embedder seam.** Queries and documents embed through typed
  `embed_query` / `embed_doc` calls with optional per-slot instruction templates
  (templates are part of the embed fingerprint), HTTP list-input batching, and a
  first-write dimension probe — writes fail closed on a dimension mismatch,
  reads fail open, deletes are never probe-gated.
- **Retrieval eval harness with an honest ceiling.** `bobclaw-core/evals/retrieval/`
  ships a 100-pair eval set, a 40-pair author-blind paraphrase set, Wilson CIs,
  and per-query paired outputs (`CEILING.md`). Measured recall@10 on the
  paraphrase set: **qwen3-embedding-4b 65%** (CI 49.5–77.9), qwen3-0.6b 40%.
  The earlier 95%/88% figures were lexical-overlap-inflated and are relabeled
  as an embedding smoke, not a retrieval claim.
- **Recall backfill past dangling vectors.** Recall now pages (bounded
  overfetch, documented safety cap) past dangling/forgotten/deprecated hits to
  reach `top_k` valid facts instead of silently truncating; dangling counts are
  logged (counts only, never contents).
- **CI + release-surface baseline runner.** `.github/workflows/tests.yml` (core /
  gateway / pipeline suites on Windows + Linux from the pinned lockfiles, `pip
  check`, and a KMM job) and `./run_baseline_tests.ps1`, which exits non-zero if
  ANY suite fails — no more green print over a red suite.
- **`UPGRADE.md`** — the supported tag-to-tag upgrade runbook.

### Changed
- **Default embedder: `granite-embedding-311m` → `qwen3-embedding-4b`**
  (768 → 2560 dims, last-token pooling; `config/memory_slots.toml`). Decided on
  the paraphrase eval above. granite remains the documented CPU-light
  alternative — note it was **not measured** on the new paraphrase set (it won
  the older F1-based suite); re-measuring it there is an open follow-up.
  **Existing memory stores must re-index** (the fingerprint guard fail-closes
  writes on mismatch rather than mixing embeddings) — see `UPGRADE.md`.
- **Compose project naming is pinned** (`name: ${COMPOSE_PROJECT_NAME:-bobclaw}`)
  and fixed `container_name`s are removed, so a renamed/re-cloned checkout keeps
  its volumes and two installs on one host can coexist by setting a distinct
  `COMPOSE_PROJECT_NAME` per install. Scripts address services via
  `docker compose exec`, never fixed container names. **Existing installs: see
  `UPGRADE.md`** — without a `COMPOSE_PROJECT_NAME` matching your old project
  name, `up` creates fresh containers/volumes and your data looks gone (it
  isn't — the old volumes remain under the old project prefix).
- **L1 fact dedup identity** is now the canonical extraction input (user +
  assistant text + extractor/prompt version); volatile turn metadata is
  excluded, so a repeated fact no longer multiplies (extractor version v1→v2:
  previously-seen facts may re-extract once after upgrade, then dedup).

### Fixed
- **Qdrant container healthcheck was always failing** — the qdrant image ships
  no `wget`, so the container never reported healthy. The probe now uses bash's
  `/dev/tcp` against `/healthz`.
- **Memory integration smokes are isolated**: they target BoB's own Qdrant
  (`:6353`) with per-run throwaway collections, proven teardown, and a hard
  write-guard that fails closed on any non-throwaway collection.

### Known limitations (honest)
- **zvec approximate search trails exact search on recall**: 21/40 vs 26/40 on
  the paraphrase set through the full production path (the eval harness's exact
  scan scores 26/40 with the same embedder). A rescoring tier over ANN
  candidates is planned for v0.99; until then Qdrant is the recommended default
  and zvec stays experimental.
- The document parser applies no hard cap on pathological single-line inputs
  (soft limits only) — a hard max is filed for v0.99.
- `pip-audit` is reported UNAVAILABLE (not silently "clean") when the tool
  isn't installed; the baseline runner treats that as neither pass nor fail.
- The two sandbox-timeout tests were failing deterministically on machines
  where AV scanning pushes `python -c` spawn latency past the old 0.5s test
  timeout (measured 1.2–2.2s per spawn under Windows Defender) — previously
  misdiagnosed as load-dependent flakes. Their timeouts now dominate spawn
  latency (8s), at the cost of a few seconds of suite wall time.

## [0.97.0]

### Added
- **Chinese localization (Simplified + Traditional).** The desktop app's UI is localized
  — 172 UI strings in en / zh-Hans (简) / zh-Hant (繁), a restart-free header language
  toggle (EN → 简 → 繁), and a role-label map. The backend threads an optional
  per-turn `locale`: when it is non-`en`, the model is directed to reply in that language
  (the desktop app sends the locale per-turn; a `switch_locale` WS message can also pin it
  to a conversation). Absent / `en` ⇒ byte-identical to before.
- **Codex planner honors an explicitly-pinned model.** When a specific model is pinned on the
  `gpt` / codex planner tier (via `switch_model` / `state.model_override`), a `gpt`-profile
  face now runs that chosen GPT model (e.g. `gpt-5.5`) natively under a ChatGPT login instead
  of only the profile's default — without being forced through the LiteLLM proxy. (The desktop
  app pins the backend/face today; a model *picker* control in the GUI is a follow-up.)
- **Faces know they're running inside BoB.** A spawn-identity card prepends a system line to
  every turn naming the platform, the face (name / role), and the backend serving it — so a
  face answers "I'm BoB's General Assistant, served by …" instead of "I have no idea I'm
  deployed." The code default is **off** (`BOB_IDENTITY_ENABLED`, byte-identical); the shipped
  `.env` deliberately **opts in** (set it false for a bare model). `BOB_IDENTITY_TEXT` overrides.

### Changed
- **Removed the preview web UI — the desktop app is the GUI.** The Preact browser stopgap
  (`bobclaw-gateway/ui/*`) is retired; the gateway now serves the JSON + WebSocket API only
  (`/` returns a small info response instead of redirecting to `/ui`). The Kotlin
  Multiplatform desktop app is the client (Android preview). This also removes the browser
  `localStorage` session-token surface. Docs updated throughout.

### Fixed
- **Codex `health_check` no longer strands a native-GPT face on a down proxy.** It gated on
  the LiteLLM proxy unconditionally, so under a team / JOAT health-walk a `planner-gpt` face
  (which needs no proxy) was wrongly marked unhealthy whenever `:4000` was down. Health is
  now the codex-CLI liveness only; a litellm-routed profile that hits a down proxy escalates
  at runtime via the existing chain.

### Notes
- Compose Multiplatform bumped 1.6.11 → 1.7.3 (KMM app).
- The KMM localization passes `:shared:jvmTest`; the runtime language-toggle *visual* check
  is a manual step (needs a display). Native-speaker review of the translations and the
  LiteLLM-via-Codex worker path remain user-validated.
- The language directive is applied on the apex/synthesis reply; fan-out worker sub-turns
  don't yet inherit the conversation locale (a follow-up — the surfaced answer is localized).
- A few interpolated / parameterized status strings in the app still render English (a
  `%s`-formatting follow-up); the 172 static UI strings are fully translated.

## [0.96.0] — first public release

**Headless-first** (CLI / MCP / agent is the usable front door); the web and Kotlin
Multiplatform desktop GUIs ship as a **preview**. Single-operator, **loopback by
default** — the gateway is exposable for trusted remote access behind a
TLS-terminating reverse proxy (see `SECURITY.md`). Supersedes the internal 0.95
review candidate (never published).

### Added
- Multi-agent orchestration engine (`bobclaw-core`, LangGraph): face routing,
  health-aware backend escalation, `Send`-based fan-out with per-backend cost/width
  caps, a deliberating council (fusion / sequential / debate shapes with a pre-close
  grounding gate), an in-graph build → verify → repair pipeline, an optional memory
  module, and a headless MCP server.
- Four services: `bobclaw-core` (7825), `bobclaw-gateway` (7826, auth + REST + web UI
  at `/ui`), `bobclaw-claude-pipeline` (7823), and `bobclaw-app` (Kotlin Multiplatform
  desktop/Android client — preview).
- Model backends spanning cloud APIs (Anthropic, Google, DeepSeek, Z.AI/GLM,
  Moonshot/Kimi, MiniMax), subscription CLIs run under your own login (`claude`,
  `codex`, `agy`, `kimi`), and local model servers (Ollama, LM Studio, llama.cpp).
- Guided Windows installer (`install-bob.ps1`) and an agent-runnable `AGENTS-SETUP.md`.
- Docker Compose infrastructure (Postgres / Redis / Qdrant), pinned dependency
  lockfiles for all three Python services, and `bobclaw-core/docker/build-sandbox.Dockerfile`.
- Apache-2.0 `LICENSE` + `NOTICE`; `README`, `ARCHITECTURE`, `SECURITY`, `COMPLIANCE`,
  and `CONTRIBUTING` documentation.

### Security
Baseline posture:
- **Loopback by default** — every service and all infrastructure bind `127.0.0.1`;
  core has no auth of its own and is never client-facing (it trusts a gateway HMAC
  scope vouch).
- **Build/verify sandbox** — LLM-written code runs inside a Docker container with
  `--network none`, a read-only root filesystem, dropped capabilities, and no host
  secrets mounted. `BUILD_SANDBOX` defaults to `docker` (fail-closed).
- **Auth** — JWT access tokens, TOTP with RFC 6238 replay protection, and scoped,
  default-deny agent bearer tokens.
- Secrets live only in the git-ignored `.secrets/bobclaw.env`; BoB never bundles,
  proxies, or transmits your provider credentials anywhere but the provider itself
  (`COMPLIANCE.md`).

Hardening applied after a security review of the initial candidate:
- `/health` no longer exposes internal service URLs (the service map moved behind auth).
- Security-response-headers middleware on every response: `Content-Security-Policy`,
  `X-Content-Type-Options: nosniff`, `X-Frame-Options: DENY`, `Referrer-Policy`.
- Per-IP failed-login lockout on `/auth/login` with exponential backoff (persisted).
- Refresh tokens gain a shorter sliding TTL (30d) **and** an absolute rotation-chain
  cap, so a stolen token cannot be rotated indefinitely; `POST /auth/revoke-all` kills
  every session at once.
- Admin password stored as a **bcrypt hash** at rest (`BOBCLAW_PASSWORD_HASH`); the
  plaintext is generated and shown once, never written to disk.
- `ALLOWED_ORIGINS` rejects wildcard/malformed entries at startup.
- `gen_secrets` now regenerates the `BOBCLAW_SECRET` example placeholder (it was kept
  verbatim before, so a default install could ship a publicly-known JWT / scope-vouch key).
- A "before you expose to a network" checklist added to `SECURITY.md`.

### Fixed
From a guided first install on a clean Windows box:
- **Core boots as shipped** — `start.py` read `config.BUILD_SANDBOX` off the config
  instance, but it (and other trailing settings) are module globals, so the server died on
  startup with an `AttributeError` while the unit suite stayed green. Now read via the
  module, with a boot smoke test guarding the regression.
- **The stack starts with no local models** — `start-embedder.ps1` / `start-extractor.ps1`
  now warn-and-skip (instead of aborting the whole stack) when their GGUF env vars are
  unset, and a new `scripts/win/start-local.ps1` brings up infra + core + gateway with no
  local-model or Task-Scheduler dependency. The installer uses it.
- **First-run database password** — the installer generates the strong `POSTGRES_PASSWORD`
  before the first `compose up` and passes `--env-file`, so the DB volume and the app agree
  on the first try (no `docker compose down -v`).
- **PowerShell 7 (`pwsh`)** is now a fail-closed prerequisite (the service scripts require
  it; Windows ships only 5.1), and the installer surfaces the TOTP enrollment URI that a
  first login needs.

### Added (Codex / GPT, out of the box)
- `planner-gpt` face — GPT via a ChatGPT-subscription login through the `codex` CLI
  (native, no proxy). A sample `litellm/config.yaml` + `scripts/win/start-litellm.ps1` stand
  up the LiteLLM proxy that Codex's non-OpenAI providers (GLM / DeepSeek / Qwen) route
  through. (`planner-gpt` was live-verified against a ChatGPT login through BoB's own
  `codex_code` path; the LiteLLM/DeepSeek proxy route is not covered by automated tests —
  validate it against your provider.)

### Notes
- v0.96 is single-operator and loopback by default; the gateway is exposable for trusted
  remote access behind a TLS-terminating reverse proxy (see `SECURITY.md`), but it is not
  a hardened multi-tenant public service. Containerized topology, one-click packaging, and
  cross-platform support are tracked toward v1.0+.
