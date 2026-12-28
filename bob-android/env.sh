# Source this file: `. ./env.sh`
# Everything lives under BOB_ANDROID_HOME (default: ~/.cache/bob-android).
export BOB_ANDROID_HOME="${BOB_ANDROID_HOME:-$HOME/.cache/bob-android}"
export ANDROID_HOME="$BOB_ANDROID_HOME/sdk"
export ANDROID_SDK_ROOT="$ANDROID_HOME"
export GRADLE_USER_HOME="$BOB_ANDROID_HOME/gradle"
export ANDROID_USER_HOME="$BOB_ANDROID_HOME/user"
export ANDROID_AVD_HOME="$BOB_ANDROID_HOME/avd"
export ANDROID_ADB_SERVER_PORT="${ANDROID_ADB_SERVER_PORT:-5038}"
if [ -z "${JAVA_HOME:-}" ] || [ ! -x "$JAVA_HOME/bin/java" ]; then
  export JAVA_HOME=/usr/lib/jvm/java-21-openjdk
fi
export PATH="$JAVA_HOME/bin:$ANDROID_HOME/platform-tools:$PATH"
