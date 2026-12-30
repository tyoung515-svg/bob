# In-place runtime upgrades

Build the image with `deploy/runtime/build.sh RELEASE_ID`. The final image step
generates `/etc/bob/runtime-payload.json` and `/etc/bob/runtime-version`.
The version contains the build ID, git revision, build epoch, and payload SHA256.
Build epoch is the release ordering key; use monotonically increasing epochs
(`SOURCE_DATE_EPOCH` may pin it for a release). Reusing a build ID is refused.

The one generated manifest inventories the permitted paths, entry types, modes,
symlink targets, sizes and file hashes. Its canonical SHA256 is the payload digest.
The image cannot contain its own compressed archive hash. The build therefore also
emits `dist/bob-runtime-RELEASE_ID.release.json`, which binds that payload/version
to the exported tarball's SHA256. Copy the tarball and release JSON into the app's
`dist-runtime/` as `bob-runtime.tar.gz` and `bob-runtime.release.json` when packaging
the installer. No runtime or installer is built by the offline upgrade tests.

## Operator commands (root inside BoB)

```
bob-runtime upgrade --payload /root/new-runtime.tar.gz --expected-sha256 HEX
bob-runtime upgrade --status
bob-runtime upgrade --resume UPGRADE_ID
bob-runtime upgrade --rollback UPGRADE_ID
bob-runtime cli update codex
```

The last line is a release step of its own, because Codex is not in the payload. Run it
after an upgrade to a release that names a newer Codex in cli-pins.json. A server that
still has Codex 0.166.0 needs it once; until then Bob's lists show no Codex version.

Going back behind that release takes two steps in this order: `bob-runtime cli undo codex`,
then `--rollback`. An older Bob starts Codex with `-p gpt`, which Codex 0.180.0 refuses,
and it has no `cli` command to take the newer Codex back.

`--force` overrides the same-version/downgrade gate only; all integrity, path,
space, isolation, health and migration-hash checks remain enforced. Only the latest
upgrade may be resumed or rolled back. A repeated payload/digest resumes an
unfinished journal; a different artifact is refused until recovery finishes.
An automatically rolled-back upgrade exits nonzero; a completed upgrade or a
successful explicit `--rollback` exits zero. JSON always states the outcome.

C4 predates these commands and its version marker. The desktop uses the existing
root WSL boundary to start a fixed systemd job. It privately copies the bundled
archive, verifies its outer digest, and loads only the two upgrade modules from
that verified archive. The same engine then validates the internal manifest and
payload. An absent installed marker is the explicit `legacy`, epoch-zero baseline.
The job survives closing the app; status polling on reconnect shows its phase.
Remote connections cannot invoke this local upgrade path. Upgrade never runs
automatically on launch/connection.

## Journal and recovery

Root-private `/var/lib/bob-upgrades/FROM-TO-ID/` retains the extracted payload,
original owned files, worker control backups, `bob.dump`, the phase journal, and
an independent recovery runner. Phase receipts and directory renames are flushed
before advancing. Runtime-owned trees are staged beside their destinations and
renamed while lane/core/gateway/bridge/worker/settings/renewal/embedder units are
stopped. Postgres, Redis and Qdrant remain running. Persistent systemd conditions
hold those runtime units off across a reboot during replacement or recovery.

The database is dumped once during backup and again after lane writers stop; the
second, quiescent snapshot is authoritative. SQL uses firstboot's existing ordered,
hashed, transactionally recorded migration runner. Its order is compatible with
core startup's execution migration order. Already recorded SQL is skipped;
changing an applied migration is refused.

Before the SQL phase, failures restore files and start the original units.
Then, before any SQL runs, the upgrade compares `init.sql` and `migrations/` of the new
release with `bob_runtime_migrations` and records the missing names once in the
journal as `migrations_pending`; a resumed upgrade does not look again.

- **Nothing pending:** the database is not changed by the upgrade, and rollback leaves
  it alone, also weeks later. Chats, tasks and pairings written since then stay. The
  old release reads what the new one wrote, so a release that writes a new kind of
  value without a migration must say so in its notes.
- **Something pending** (even if only part of it was applied): rollback restores files and
  **replaces the entire `bobclaw` database from `bob.dump`**: it drops/recreates this
  fixed-name database, then uses `pg_restore --single-transaction --exit-on-error`.
  Recreation removes objects introduced by the failed release; `pg_restore --clean`
  alone would leave them behind. Changes since that snapshot are lost, including
  changes made after a successful upgrade if manual rollback is used later.

A journal of an older engine has no `migrations_pending`. If its SQL phase was
reached, rollback replaces the database as before. `bob-runtime upgrade` runs the
engine that is already installed, so the record starts with the upgrade after the one
that brings it.

Database restore failure leaves a durable `rollback_failed` receipt and boot
inhibition, and can be retried. Do not delete the journal or backup to clear it.

If rollback restored C4's CLI, or a crash interrupted replacing the CLI itself,
use the independent runner retained with the journal:

```
/opt/bob/.venv/bin/python -I /var/lib/bob-upgrades/UPGRADE_ID/runner/runtime_upgrade.py --resume UPGRADE_ID
/opt/bob/.venv/bin/python -I /var/lib/bob-upgrades/UPGRADE_ID/runner/runtime_upgrade.py --rollback UPGRADE_ID
```

The new version is published only after `bob-health` (including each active lane's
core/gateway `/health`) succeeds. Resuming at health/publication restarts units and
rechecks live health. Setup-only oneshots remain manual; newly enabled long-running
services/timers and C5 egress instances start through the journaled activation path.

## Preserved data and hooks

Payload extraction selects only `/opt/bob`, `/usr/local/lib/bob_runtime`,
`/usr/local/libexec/bob`, `/opt/llama`, Bob bin helpers, packaged Bob unit files,
and the memory-slot default. It never extracts rootfs accounts, `/var/lib/bob`,
lane.env, credentials, model weights, database directories or embedder.env.
An edited memory-slot default (including a selected embedder's dimension) is
retained. Env refresh regenerates roles with missing defaults, preserving existing
factor/provider/storage secrets and explicit policy choices; lane.env is unchanged.

The C5 hook registry adds the Builder profile without reprovisioning lane data.
If S1b's `bob-egress-proxy@.service` is packaged, it provisions only that role's
dedicated, journal-reserved UID, merges the bounded-proxy profile/config, writes
the two egress drop-ins and activates the proxy/firewall for active lanes. This
matches the inspected S1b UID/port/unit contract; it never falls back to unrestricted
egress. Rollback restores worker profiles/drop-ins and prior firewall units.
New egress identities remain reserved/inactive after rollback; UIDs are never
recycled. Retained/disabled lanes get configuration refresh but are not started.

OS packages, `/opt/python`, MCP/browser binaries and unrelated runtime dependencies
are outside this payload. A release needing a missing Python interpreter or a
changed root layout is refused before stopping services and needs an explicit
dependency migration. Kernel/systemd, real Postgres and disposable C4-to-C5 upgrade
acceptance must run on Linux/WSL before promotion; offline tests do not prove them.


## CC1 Claude Code pin and payload (2026-11-18)

The image installs the unmodified official glibc linux-x64 Claude Code 2.1.358
binary root:root, mode 0755, at /usr/local/bin/claude using fetch-checked.sh.
The exact URL, SHA-256, 326,460,080 binary bytes and proprietary-license note
are in deploy/runtime/cli-pins.json and the Containerfile build arguments.
This binary is now an explicit runtime-payload root, so upgrades and rollback
include it. Codex is not in the payload: an installed server keeps its Codex until
`bob-runtime cli update codex` is run (see below).
Claude is not covered by Bob's source license: see the linked Anthropic product
preinstallation conditions and applicable Commercial/Consumer Terms.

Every worker/setup launch disables the auto-updater and nonessential traffic.
Subscription setup never imports Windows configuration or API-key credentials.
Fresh provisioning and the idempotent cc1-claude-setup upgrade hook create the
private lane config, fixed profile and worker mount; core receives only sanitized
root-published enrollment metadata. No Claude turn adapter ships in CC1.

The binary adds 355.63 MiB before image/layer/tar overhead. Image and compressed
archive growth must be measured on comparable baseline/candidate builds; it was
not measured in the Windows sandbox. Use the same source epoch, base image and
build options. For an uncommitted candidate, set BOB_RUNTIME_WORKTREE=1 before
build.sh (its default builds HEAD and would omit the changes). Compare docker
image inspect --format '{{.Size}}' IMAGE and stat -c %s on both exported .tar.gz
files. Full operator commands and live acceptance are in CC1-REPORT.md.


## Newer Claude Code or Codex without a Bob update (2026-12-29)

    bob-runtime cli status
    bob-runtime cli update claude      # or codex
    bob-runtime cli undo claude        # or codex

Root only. It asks only downloads.claude.ai/claude-code-releases and
github.com/openai/codex/releases, and takes no address or version from the caller.
A new program is used only when the publisher's SHA-256 matches and the program,
started as nobody in an empty home without a sign-in, still accepts Bob's own turn
flags. Claude Code also names the exact model behind each short name; that list
lies beside the program and is the one Bob offers. `bob-core` needs no restart.

Programs lie in /usr/local/lib/bob-cli/<name>/<version>, and /usr/local/bin/<name>
becomes a link that is switched in one step while no turn of that program runs. The
current and the previous version are kept; the image's own program is the first
previous one. A Bob update that carries an older Claude Code leaves the newer one that
was in use; a version taken back with `undo` stays away. A Bob update that carries a
newer Claude Code replaces it. A new container starts with the image's programs again.

Codex 0.180.0 needs codex-code-mode-host beside it, or its models cannot call Bob's
tools. A server installed before this release has Codex 0.166.0 without that helper:
run `bob-runtime cli update codex` once after the update.

An answer with ok=false names the reason in `error.code`: publisher_unreachable,
checksum_mismatch, contract_changed, program_busy, no_space, nothing_to_undo,
in_progress. The old program stays in every one of these cases.


## Model lists that stay current (2026-12-29)

Core reads the ChatGPT account's list at start and once a day (an hour later when the
connection failed), and when the owner or their Assistant asks. An expired sign-in is
renewed through the same lock and code as a chat turn. A renewal spends the old token,
so none starts while the worker side cannot save the new one, and one that has started
ends before core stops. The list lies in the lane's
model-lists.json, written by core; lane.env stays root's. A new list applies without
a restart, and the chosen model never changes by itself. A failed reading keeps the old
list with its date and the reason.

`sonnet` now means Sonnet 5.6 and `opus` Opus 5.6, because the newer Claude Code says so.
