#!/usr/bin/env bash
# Usage: build.sh [version] [docker build options, e.g. --build-arg UV_SHA256=...]
set -euo pipefail
root=$(git -C "$(dirname "$0")" rev-parse --show-toplevel)
version=${1:-$(git -C "$root" describe --always --tags HEAD)}
if [[ $# -gt 0 ]]; then shift; fi
[[ $version =~ ^[a-zA-Z0-9][a-zA-Z0-9._-]*$ ]] || { echo 'Invalid version' >&2; exit 2; }
# portal/portal-broker.py is the canonical broker and portal-broker/ holds a copy of it. An
# image built from an older copy lacks what the app expects, so refuse a copy that differs.
# Both live in this repository; BOB_APP_REPO names another checkout to compare with.
app_repo=${BOB_APP_REPO:-$root}
if [[ ${BOB_BROKER_SYNC_SKIP:-0} != 1 && -f $app_repo/portal/portal-broker.py ]] &&
    git -C "$app_repo" rev-parse --git-dir >/dev/null 2>&1; then
    if [[ ${BOB_RUNTIME_WORKTREE:-0} == 1 ]]; then
        ours=$(git -C "$root" hash-object portal-broker/portal-broker.py)
        theirs=$(git -C "$app_repo" hash-object portal/portal-broker.py)
    else
        ours=$(git -C "$root" rev-parse HEAD:portal-broker/portal-broker.py)
        theirs=$(git -C "$app_repo" rev-parse HEAD:portal/portal-broker.py)
    fi
    [[ $ours == "$theirs" ]] || {
        echo "portal-broker/portal-broker.py differs from portal/portal-broker.py in $app_repo." >&2
        echo 'Bring the two copies together and commit both before building (BOB_BROKER_SYNC_SKIP=1 overrides).' >&2
        exit 1
    }
fi
context=$(mktemp -d)
container=
temporary=
cleanup() {
    if [[ -n $container ]]; then docker rm -f "$container" >/dev/null || true; fi
    if [[ -n $temporary ]]; then rm -f -- "$temporary"; fi
    rm -rf -- "$context"
}
trap cleanup EXIT
# The staging tree holds only allowlisted public source; make it readable by the image builder regardless
# of the caller's umask (mktemp -d is 0700). Nothing outside this fresh directory is touched.
chmod 0755 "$context"
# Ship an explicit allowlist only: tests, notes and documents do not belong in an image
# that people install.
if [[ ${BOB_RUNTIME_WORKTREE:-0} == 1 ]]; then
    # Explicit opt-in for reviewable, uncommitted candidates; never stage or commit.
    (umask 022; python3 "$root/deploy/runtime/snapshot.py" "$root" "$context")
else
# git archive writes every entry group-writable (tar.umask defaults to 002) and tar run as root
# keeps the archived mode whatever the umask, but Bob's own source tools refuse to read
# group-writable files. Ask for 0644/0755 at both ends.
(umask 022; git -C "$root" -c tar.umask=0022 archive --format=tar HEAD -- \
    bobclaw-core bobclaw-gateway portal-broker migrations init.sql deploy LICENSE NOTICE .secrets/bobclaw.env.example \
    bobclaw-phone/bobclaw_phone bobclaw-phone/requirements-runtime.txt \
    bobclaw-telegram/bobclaw_telegram bobclaw-telegram/requirements-runtime.txt \
    ':(exclude)bobclaw-core/tests' ':(exclude)bobclaw-gateway/tests' \
    ':(exclude)bobclaw-core/tasks' ':(exclude)bobclaw-core/BOB-LEDGER-REVIEW.md' ':(exclude)*.bak-*' \
    ':(exclude)deploy/runtime/tests' \
    | tar --no-same-permissions --no-same-owner -xf - -C "$context")
fi
[[ -f $context/deploy/runtime/Containerfile ]] || {
    echo 'HEAD has no runtime Containerfile; git archive intentionally excludes uncommitted files.' >&2
    exit 1
}
image="bob-runtime:$version"
docker build --file "$context/deploy/runtime/Containerfile" --tag "$image" "$@" \
    --build-arg "BOB_BUILD_ID=$version" \
    --build-arg "BOB_GIT_REV=$(git -C "$root" rev-parse HEAD)" \
    --build-arg "BOB_BUILD_EPOCH=${SOURCE_DATE_EPOCH:-$(date +%s)}" "$context"
mkdir -p "$root/dist"
output="$root/dist/bob-runtime-$version.tar.gz"
[[ ! -e $output && ! -e $output.sha256 ]] || { echo "Refusing to overwrite $output" >&2; exit 1; }
container=$(docker create "$image")
temporary=$(mktemp "$root/dist/.bob-runtime.XXXXXX")
docker export "$container" | gzip -n > "$temporary"
mv -- "$temporary" "$output"
temporary=
(cd "$root/dist" && sha256sum "bob-runtime-$version.tar.gz" > "bob-runtime-$version.tar.gz.sha256")
# The outer tar hash cannot be embedded in itself. Ship this sidecar with the app.
docker cp "$container:/etc/bob/runtime-version" "$root/dist/bob-runtime-$version.version.json"
python3 - "$output" <<'PY'
import hashlib, json, pathlib, sys
archive = pathlib.Path(sys.argv[1])
version = json.loads(archive.with_name(archive.name.removesuffix('.tar.gz') + '.version.json').read_text())
with archive.open('rb') as stream:
    version['archive_sha256'] = hashlib.file_digest(stream, 'sha256').hexdigest()
archive.with_name(archive.name.removesuffix('.tar.gz') + '.release.json').write_text(json.dumps(version) + '\n')
PY
printf '%s\n%s\n' "$output" "$output.sha256"
