<p align="center">
  <img src="bobclaw-app/brand/mascot-crest.png" alt="BoB" width="200">
</p>

<h1 align="center">BoB</h1>
<p align="center"><strong>Build · Orchestrate · Bind</strong> — a <a href="https://canopyseeds.com">Canopy Seed</a> project.</p>
<p align="center"><em>Your own team of AI agents, on your own machine.</em></p>

---

BoB is an always-on team of AI agents that you own. It runs on **your** machine,
under **your** logins and keys. It sends each piece of work to the model that suits it,
can have a second model review what the first one built, remembers what it learns, and
lets you set how much it may do to your files, your PC and the network without asking.

> **0.99.2 — source release, updated 31 December 2026.** New since 0.99.1: an Android phone
> and tablet app that you connect by scanning a code, one calendar, project board and Library
> shared by all your devices, reminders, a look you can change by hand or by asking an agent,
> replies that you can follow from every device, and a model for each agent.
>
> **New in this update:** the Builder shows what each reply changed, with **Undo** and **Bring
> it back**, on the computer and on the phone. Agents can work in folders on your Linux or
> Windows PC when BoB itself runs on a server. Pages, small apps and websites open inside
> Bob. `CHANGELOG.md` has the whole list.
>
> **This is the source of 0.99.2.** The ready-made Windows installer on the Releases
> page is still **0.99.1**, and it has none of the new parts. There is no ready-made phone
> app to download yet; you build it. The Windows version of 0.99.2 has not been tested.
> **Workflows are still a preview:** a run may stop before it finishes. Read `SECURITY.md`
> before exposing the gateway.

## See it

The pictures show the real apps, in the dark look, with a made-up household and sample answers.
The phone pictures come from Android's emulator. [`docs/APPS.md`](docs/APPS.md) is the full tour,
screen by screen; the short one is on [canopyseeds.com](https://canopyseeds.com/apps/).

**On the computer**

![Bob on a computer: Assistant plans the drive to a lake cabin with a timetable and a packing reminder, with the steps it took listed below.](docs/screenshots/desktop-chat.png)

Ask for something in your own words. Under the answer you can open the steps that BoB took.

![Bob on a computer: two things wait for a decision. One is a question with two answers to pick from, the other a board change with Deny and Approve buttons.](docs/screenshots/desktop-needs-you.png)

Under **Needs you** you answer an agent's question, or read what it wants to do and approve or
deny it.

![Bob on a computer: a project board with five columns and nine household projects, next to a chat.](docs/screenshots/desktop-board.png)

On the project board you drag a project to its next stage and open it for its tasks and chats.

![Bob on a computer: next to the chat with the Builder, a list of what one reply changed, with the old and new lines of a small budget program and an Undo button.](docs/screenshots/desktop-changes.png)

Under each reply of the Builder stands what it changed. **See changes** shows the lines, and
**Undo** takes back that one reply.

**On the phone**

| ![Bob on a phone: Tuesday 29 December with two tasks, lunch, a vet visit and dinner.](docs/screenshots/phone-today.png) | ![Bob on a phone: Assistant sums up a school letter in three points and confirms two new tasks.](docs/screenshots/phone-chat.png) | ![Bob on a phone: two things wait for a decision, a board change and a question about a free evening.](docs/screenshots/phone-needs-you.png) |
| --- | --- | --- |
| **Today:** see your day, tick off a task, add a reminder. | **Chats:** go on with a conversation that you began on the computer. | **Needs you:** approve or deny while you are out. |

## Why BoB

The most capable models live behind someone else's login, and that access can change
under you: new gates, price changes, regional restrictions, waitlists. Renting an
intelligence is not the same as owning your workflow. **BoB is the opposite bet:**
your machine, your credentials, your data. Nobody can revoke it, because there is no
one in the middle.

What BoB adds comes after "just call an LLM":

- **Sovereignty.** Every model is reached with your own key or your own subscription
  sign-in. BoB never proxies, resells or shares anyone's access. (See `COMPLIANCE.md`.)
- **Verification.** A workflow has its own review and fix stages, so what one model
  builds is checked by another before it reaches you. *(Workflows are a preview.)* The
  Builder works in an isolated worker whose network access is limited to an allowlist.
- **Orchestration.** A request can go to a single agent, or run as a staged job in which
  different agents, on different models, plan, build, review and fix.
- **Always on.** BoB is a service, not a chat window. Its memory, projects and running
  work carry on between conversations. On a server it runs around the clock, and a reply
  goes on when you close the app. On a Windows PC, BoB runs while the desktop app is open.
- **With you.** The phone app talks to your own BoB over an encrypted link. There is no
  account to make, and nothing to open on your router.
- **Your rules.** You choose how much freedom the Builder has: it proposes changes for
  you to apply (Suggest), asks before each change (Approve), or makes ordinary edits and
  runs ordinary commands on its own (Auto). A fourth mode with no questions exists; it
  has to be confirmed and switches itself off after two hours at most. Work on your own PC is
  off until you switch it on, and it has the same choice: ask, automatic, or no questions.
- **A way back.** Under a Builder reply stands what it changed. You can look at every line,
  undo that one reply, or bring it back. What you changed yourself in between stays.

## Work at the level that fits the job

Some work wants a conversation. Some wants a crew you can walk away from. BoB lets you
pick the level for each piece of work, and move between them.

| Level | What you do | What BoB does |
| --- | --- | --- |
| **Talk to one agent** | Open a conversation with the Assistant, Planner, Researcher, Builder, Reviewer, Fixer or Orchestrator, and choose the provider and model for it. | Answers on that model, with your memory and projects in reach. |
| **Hand a job to a crew** | Describe the outcome and start a workflow from the Library. | Runs plan, build, review and fix as separate stages, each with its own agent and model. *(Preview.)* |
| **Leave it running** | Start the work and do something else. | Carries on in the background and collects anything that needs a decision under **Needs you**, on the PC and on the phone. *(Preview. Agent work you put on the calendar waits for **Run now**; it does not start by itself yet.)* |
| **Drive it from another agent** | Point an MCP-capable agent, such as Claude Code or Codex, at BoB. | Offers its agents, memory, projects and runs to that agent as tools, within the access you granted. The first call, `bob_map`, says what is there and what waits. *(From-source installs today.)* |

## A library that grows with you

BoB is meant to get more capable the longer you use it. The **Library** is your
inventory of apps, workflows and tools. Save a workflow that worked, sketch a new one on
a canvas, keep an app BoB built for you, and open that app on your phone. Each thing you
add is something you can run again, change, or build the next thing on. Ask for a small
page or app, and it opens in a window inside Bob, on the computer and on the phone; websites
that you keep there do too. Agents can also write down a procedure that worked as a **skill** and use it again later.

## Install

| You want | Way in | Version you get |
| --- | --- | --- |
| BoB on a Windows PC, quickly | The Windows installer, below | 0.99.1 |
| 0.99.2 with the phone link and the isolated Builder | Build the packaged runtime yourself: [`AGENTS-SETUP.md`, section 4](AGENTS-SETUP.md#4-the-packaged-runtime-from-source) | 0.99.2 |
| A plain server to work on BoB itself | Docker or from source: [`AGENTS-SETUP.md`, sections 2 and 3](AGENTS-SETUP.md) | 0.99.2 |
| The phone app | Build it: [`bob-android/README.md`](bob-android/README.md). It needs the packaged runtime, 0.99.2 | 0.99.2 source; the app counts its own versions |

### Windows installer (preview, 0.99.1)

You need 64-bit Windows 10 (version 2004 or later) or Windows 11, about 20 GB of free
disk space, an administrator account for the install, and an authenticator app on your
phone.

1. Download `BoB_0.99.1_x64-setup.exe` from
   [Releases](https://github.com/tyoung515-svg/bob/releases) and run it. The installer is
   not signed yet, so Windows shows "Windows protected your PC"; choose **More info**, then
   **Run anyway**.
2. Open BoB and choose **Set up Bob on this PC**. BoB installs its runtime into its own
   WSL 2 distribution. If WSL is not installed, setup shows the three steps to add it;
   that needs one restart. Docker Desktop is not required.
3. Create your lane: a name and a password of at least 10 characters. A lane is one
   person's private space, with its own login, conversations, memory and workspace.
4. Scan the QR code with your authenticator app. BoB asks for a code when you sign in
   and when you change your password or security settings.
5. Optionally install the local embedder (about 0.6 GB), which lets BoB find memories by
   meaning.
6. Connect a model, as described below, and start a conversation.

To update later, run the newer installer over the one you have, open BoB and press
**Upgrade** on the **BoB update available** card (**Bob update available** from 0.99.2 on).
BoB saves a backup of its runtime first and keeps your lane, memory and sign-ins.

### From this repository

Follow **[`AGENTS-SETUP.md`](AGENTS-SETUP.md)**. It covers the datastores, the database
migrations, secrets, your lane, a model backend and first sign-in, and an AI agent can run
it for you. It also says which way in gives you which features: the plain source install has
no phone link and no isolated Builder, the packaged runtime has both. Upgrading an existing
install is a separate runbook: **[`UPGRADE.md`](UPGRADE.md)**.

The desktop app builds on Linux too. There it connects to a BoB server over SSH; setting BoB
up on the same PC with one click is Windows only.

### Connect your phone

1. Build and install the app ([`bob-android/README.md`](bob-android/README.md)). It needs
   Android 12 or later.
2. In the desktop app, open **Settings → Phones** and press **Add a phone**. Choose whether
   this phone may approve things or only chat, and press **Show code**.
3. On the phone, press **Scan QR code**. Both screens then show the same four digits.
4. Compare them, and press **Allow** on the computer.

The code works once and for ten minutes. You can remove a phone on the same page at any time.

Without the app, you can also reach BoB from **Telegram** or **Discord** through a bot of your
own. In the Windows app you set it up on the same page; on a Linux server you do it on the
command line ([`AGENTS-SETUP.md`](AGENTS-SETUP.md)). Those chats pass through Telegram's or
Discord's servers and are not end-to-end encrypted.

## Connect a model

BoB needs at least one model. In the desktop app, use first-run setup or
**Settings → Keys & sign-ins**.

| How | Providers | What happens |
| --- | --- | --- |
| **Claude subscription** | Claude | You sign in on Anthropic's own page. BoB then runs Anthropic's own Claude Code program, unmodified, under your login. |
| **ChatGPT subscription** | ChatGPT | You sign in on OpenAI's own page, through OpenAI's Codex program. BoB then sends your turns to OpenAI's Codex service with that sign-in. |
| **API key** | OpenAI, Anthropic, DeepSeek, Google, GLM (Z.ai), Kimi (Moonshot), Qwen (Alibaba Model Studio) | You paste a key. It is stored in your lane on your machine. |
| **Local models** | Ollama, LM Studio, llama.cpp | On from-source installs, set the address in your lane. New in 0.99.2: in the Windows app, the **Local** page finds the engines and models on your PC and can offer them to BoB. *(Not tested on Windows in its final form.)* |

Each provider has a default model. In any conversation you can pick **Provider**, then
**Model**, and for models that support it how much **Effort** to spend. Under
**Settings → Models** you can give each agent a model of its own, or ask the Assistant to
do it.

## What's inside

| Part | Role |
| --- | --- |
| Desktop app (`portal/shell`) | The window you work in: agents, workspace, tasks and calendar, projects, memory, library, and the things that need your decision. Tauri and React. |
| Phone and tablet app (`bob-android`) | **New.** Today, board, chats, decisions, Explore and reminders on Android. Kotlin and Jetpack Compose. |
| Phone link (`bobclaw-phone`) | **New.** One small service per lane that lets paired phones in over an encrypted peer-to-peer link ([iroh](https://www.iroh.computer/)). |
| `bobclaw-core` | The engine: agents, routing, workflows, memory and all model backends. |
| `bobclaw-gateway` | Login (password and authenticator), chat, and the REST and WebSocket API. |
| Broker and workers | Carry requests between the app and the runtime, and run Builder work in isolation with a network allowlist. |
| Runtime image | Everything above, with Postgres, Redis, Qdrant and a local embedder, packaged as one WSL distribution for the installer. |
| `bobclaw-tui` | A terminal front end, for from-source installs. |
| `bobclaw-telegram` | Telegram and Discord front ends. The runtime image runs them per lane; from source, Telegram only. |
| `bobclaw-app` | The earlier Kotlin desktop and Android app. `portal/shell` and `bob-android` have replaced it; it does not work with this release and is kept for reference. |

## Status and scope

**Works:** seven agents with several conversations at once; ChatGPT and Claude sign-in and
API keys; a model per agent and per conversation; Builder writes and commands with
approvals, a list of changes with Undo under each reply, and versions you can go back to; work
in chosen folders of a Linux or Windows PC over a server connection; memory with a local embedder; a calendar, tasks,
a project board and a Library that the PC, the phone and the agents share; replies that
belong to the server, so every device can follow them; a look you can change; the phone and
tablet app.

**Checked how:** on Linux, the runtime image and the from-source server were installed, and
both were updated from 0.99.1. The desktop app and the phone app were built. Most checks of
the phone app were automated or done on Android's emulator. Development builds are in daily
use on a Linux server, a Linux PC, a Windows PC connected to that server, a phone and a tablet.
Undo was also tried with random work by several people at once; the known gaps are in
`CHANGELOG.md`.

**Preview:** workflows and unattended runs.

**Not checked yet:**

- The Windows version of 0.99.2 as a whole: installer, in-app upgrade and the Local page. The
  newest changes, among them the list of changes and Undo, have not been built on Windows yet.
- A reminder ringing on a physical phone. It is built and has automated tests, but nobody
  has confirmed it on a real one.

**Not there yet:** a ready-made download of the phone app, an iPhone app, a 0.99.2 Windows
installer, scheduled work that starts by itself, a signed installer, and a desktop app for
macOS.

BoB is for one owner per install. Lanes keep each person's conversations, memory and
workspace apart, and code that a model runs in one lane cannot read another lane's files
or sign-ins. The services behind the lanes share one database, though, so lanes are not a
wall between people who do not trust each other. Apart from the encrypted phone link (UDP,
packaged runtime only), BoB listens on loopback only by default. It is not a hardened
multi-tenant public service; see `SECURITY.md` before changing that. This build ships with
generous limits, so that a job can finish. You can tighten them yourself.

## Roadmap to 1.0

- **Next:** the Windows version of 0.99.2 tested and published as an installer, and a phone
  app you can download.
- **1.0:** workflows out of preview, scheduled work that starts by itself, a signed
  installer, and BoB staying up on Windows without the app window.

## Documentation

- **[`docs/APPS.md`](docs/APPS.md)** — a tour of the desktop app and the phone app, with pictures
- **[`AGENTS-SETUP.md`](AGENTS-SETUP.md)** — installing from this repository, step by step or run by an agent
- **[`bob-android/README.md`](bob-android/README.md)** — building the phone app and connecting it
- **[`UPGRADE.md`](UPGRADE.md)** — upgrading an existing install
- **[`ARCHITECTURE.md`](ARCHITECTURE.md)** — services and the operating model
- **[`SECURITY.md`](SECURITY.md)** — the loopback-by-default posture; read before exposing anything
- **[`COMPLIANCE.md`](COMPLIANCE.md)** — using your own subscriptions and keys within each vendor's terms
- **[`CONTRIBUTING.md`](CONTRIBUTING.md)** — running the tests, project layout
- **[`CHANGELOG.md`](CHANGELOG.md)** — release notes

## License

[Apache-2.0](LICENSE). A [Canopy Seed](https://canopyseeds.com) project.
