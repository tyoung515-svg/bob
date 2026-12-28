# Bob for Android

The phone and tablet app for BoB. It shows your day, your board, your chats, the decisions
that wait for you, and the apps and files in your Library. It works with **your own** BoB: there is
no account to make, and no company server that holds your data.

A tour with pictures is in [docs/APPS.md](../docs/APPS.md).

## What it needs

- A phone or tablet with **Android 12 or later** and a 64-bit ARM processor (nearly all
  current ones).
- A running BoB **0.99.2 from the packaged runtime**. Version 0.99.1, which the ready-made
  Windows installer still gives you, has no phone link. Neither has the plain install from
  source. [AGENTS-SETUP.md, section 4](../AGENTS-SETUP.md#4-the-packaged-runtime-from-source)
  shows how to get the runtime.
- The desktop app, once, to allow the phone.

**There is no ready-made download yet.** You build the app yourself, as described here.

The app has a version number of its own. In this release Android shows **0.5.6** for it. It
belongs to BoB 0.99.2.

## Build it

You need JDK 21 and three parts of the Android SDK. With Google's
[command-line tools](https://developer.android.com/studio#command-line-tools-only):

```bash
sdkmanager --sdk_root="$HOME/.cache/bob-android/sdk" \
  "platform-tools" "platforms;android-37.1" "build-tools;36.0.0"
```

`build.sh` keeps the SDK, Gradle and its downloads together in `~/.cache/bob-android`, apart
from any other Android setup. Set `BOB_ANDROID_HOME` to use another folder; the SDK is then
expected in its `sdk` subfolder. If your JDK is not in `/usr/lib/jvm/java-21-openjdk`, set
`JAVA_HOME` too.

```bash
cd bob-android
./build.sh
```

The script is for Linux. The finished app is `app/build/outputs/apk/debug/app-debug.apk`.

Put it on the phone in one of two ways:

- **With a cable:** switch on USB debugging in the phone's developer options, then run
  `adb install -r app/build/outputs/apk/debug/app-debug.apk`.
- **Without a cable:** copy the file to the phone and open it there. Android asks whether
  this source may install apps.

This is a *debug* build, signed with a key that only your computer has. Later versions
that you build on the same computer install over it. A version signed by somebody else, such as a
future download, will not: you would have to remove the app first and connect it again.

Run the tests, which need no phone, with:

```bash
./build.sh :app:testDebugUnitTest
```

## Connect it to your BoB

1. On the computer, open BoB, go to **Settings → Phones** and press **Add a phone**. Choose
   **Chat and approve** or **Chat only**, then **Show code**.
2. On the phone, press **Scan QR code**. Without a camera, press **Paste a link** and paste
   the link that **Copy link** gives you on the computer.
3. Both screens show the same four digits. Compare them.
4. Press **Allow** on the computer. The phone opens on **Today**.

What happens here, in plain words:

- The code holds the address of your BoB and a secret that works **once**, for **ten
  minutes**. Scanning it only makes a request. Nothing is connected until you press Allow,
  and the four digits show that the request comes from *your* phone.
- The phone makes a key of its own. From then on, BoB knows the phone by that key. It never gets
  your BoB password or your authenticator.
- Phone and BoB talk directly when the networks allow it. When they do not, the data passes
  through a public relay of the [iroh](https://www.iroh.computer/) project. It is encrypted
  between your phone and your BoB, so the relay cannot read it.
- You need no open port on your router, and it works from mobile data.
- A **Chat only** phone can read, chat, rename or delete chats, and change the look. It cannot
  approve anything, and it cannot change your calendar, board or Library.
- To end the connection, press **Remove** next to the phone on the computer. Do this at once
  if you lose the phone.

Want to look around first? **Try with sample data** on the first screen shows the app with
made-up content and no connection.

## Good to know

- The app keeps its connection open, so Android always shows a small Bob notification. This is how
  messages arrive without a push service from Google or anybody else.
- Chats, the calendar and other work that you have seen are kept on the phone, encrypted, so
  that you can read them without a connection. Messages that you write offline are sent later.
- The app asks for the camera (only to scan the code) and for notifications (replies,
  decisions, reminders). It also sets exact alarms, so that reminders come on time.

## What is not there yet

- A download, an app store entry, or automatic updates.
- An iPhone version.
- Sending photos, voice or files to Bob. Text that you share from another app does work.
- The **Memory**, **Workspace** and **Local** pages. Use the desktop app for these, and for
  models, keys and sign-ins.
- Work that starts by itself at a set time. Agent work in the calendar waits for **Run now**.
- Proof that a reminder rings on a real phone. The feature is there and has automated tests,
  but no person has confirmed it yet. Some phone makers stop apps in the background to save
  power, so try it before you rely on it.

## Where things are

| Path | What it is |
| --- | --- |
| `app/src/main/java/app/bob/companion/` | The screens |
| `app/src/main/java/app/bob/companion/link/` | The encrypted link, the saved data and its key |
| `app/src/main/java/app/bob/companion/look/` | Draws the look that PC and phone share |
| `app/src/main/assets/look/` | The recommended look and the list of settings |
| `app/src/test/` | Tests that run without a phone |
| `tools/` | A stand-in for BoB, for checks on the emulator |
| `licenses/` | Licences of the fonts in the app |

The other end of the link is [`bobclaw-phone`](../bobclaw-phone).
