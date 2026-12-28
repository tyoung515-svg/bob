#!/usr/bin/env bash
# Build the debug APK (signed with the debug key).
set -euo pipefail
cd "$(dirname "$0")"
. ./env.sh
mkdir -p "$ANDROID_USER_HOME"
./gradlew --no-daemon :app:assembleDebug "$@"
echo "APK: $(pwd)/app/build/outputs/apk/debug/app-debug.apk"
