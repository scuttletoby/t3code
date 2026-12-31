# The fork's phone build (Android)

Fork only ([#879](https://github.com/scuttletoby/t3code/issues/879)). The workflow
[`fork-mobile-android.yml`](../../.github/workflows/fork-mobile-android.yml) builds the phone app
(`apps/mobile`) from a fork commit as an Android release APK that installs **next to** the stock T3 Code
app, not over it:

- Its own application id, `com.t3tools.t3code.fork` (the stock id plus `.fork`), and its own name,
  **T3 Code Fork**. The stock app keeps its id and its data.
- Over-the-air updates off (`T3CODE_MOBILE_UPDATES_ENABLED=0`): the fork app runs exactly the code it
  was built from and never downloads upstream's JavaScript updates.
- Signed with the fork's own key. A run without the key is refused; nothing is ever signed with a
  shared debug key.
- One ABI, `arm64-v8a` (every current Android phone).
- The version code is the minutes since 2026-01-01 (UTC), so every later build installs as an
  update of an earlier one. The version name is the app's version plus `-fork.<commit>`.

The Gradle side is a fork-owned init script
([`fork-android.init.gradle`](../../.github/scripts/fork-android.init.gradle)), so no upstream file
changes. Every number and check is in
[`fork-android.py`](../../.github/scripts/fork-android.py), tested by `fork-android.test.py`.

## Build one

On GitHub: **Actions → Fork phone build (Android) → Run workflow** on `main` (a run on any other
branch is refused). Or:

```sh
gh workflow run fork-mobile-android.yml -R scuttletoby/t3code --ref main
```

A dispatch builds only the current tip of `main`, read when the run plans, and dispatches run one at a
time. So "Re-run all jobs" on an older run is refused once `main` has moved on: it would build old code
with a new, higher version code, which phones would take as an update. Dispatch a new run instead.
"Re-run failed jobs" is fine: it keeps that run's plan and version code.

The signed APK and its SHA-256 are kept on the run for 30 days, as the artifact
`t3code-fork-android-<version code>`. To install it, download it on the phone (or `adb install` it) and
allow installs from that source once. Attaching it to a fork release is the next part of #879.

A pull request that changes the workflow or its scripts builds the same APK when it gets the label
`fork:merge-ready` (a build takes over 20 minutes, so pushes start none), and `main` builds once a day.
Both sign with a key made for that run only, which is thrown away: they test the signing path, and keep
nothing. A red daily build opens the issue **Fork phone build (Android) daily failed**; the next green one
closes it.

## How the key is kept

The build job runs the app's and its dependencies' build code and gets no secrets. A second job,
the sign job, gets the key: it checks out only `.github/scripts`, downloads the unsigned APK, aligns
it, signs it, and checks that it has exactly one signer, a v2 or newer signature, the pinned
certificate, the fork's application id, the run's version code, a version name ending in
`-fork.<commit>` and the fork's name, is not debuggable, and has over-the-air updates off
(`expo.modules.updates.ENABLED` is `false` in the `<application>` meta-data, the only one
expo-updates reads; a `false` entry elsewhere, such as under an activity, does not count) in the
manifest the APK was really built with, read from the APK itself. Anything else is refused, and no signed file is kept. The key is written to a private
temporary folder for the signing only and removed afterwards.

The key lives in the repository Environment **`fork-android-release`**, which only `main` can use:

| Name                             | Kind     | What                                                      |
| -------------------------------- | -------- | --------------------------------------------------------- |
| `FORK_ANDROID_KEYSTORE_BASE64`   | secret   | the PKCS12 keystore, base64; its key's alias is `t3-fork` |
| `FORK_ANDROID_KEYSTORE_PASSWORD` | secret   | the keystore's password (also the key's)                  |
| `FORK_ANDROID_CERT_SHA256`       | variable | the key's certificate SHA-256; a different key is refused |

## One-time set-up (the owner)

Once, on a machine with a JDK (`keytool`) and `gh` signed in as a repository admin. The commands
work in bash or zsh, on Linux or macOS. Keep the keystore
file and its password somewhere safe (a password manager): Android installs an update only when it is
signed with the same key, so a lost key means uninstalling the fork app (and its data) to install a
build signed with a new one.

```sh
umask 077
printf 'New keystore password: '; stty -echo; read -r FORK_ANDROID_KEYSTORE_PASSWORD; stty echo; echo
export FORK_ANDROID_KEYSTORE_PASSWORD
sha256() { if command -v sha256sum >/dev/null; then sha256sum; else shasum -a 256; fi; }
keytool -genkeypair -keystore t3-fork-android.p12 -storetype PKCS12 \
  -storepass:env FORK_ANDROID_KEYSTORE_PASSWORD -alias t3-fork \
  -keyalg RSA -keysize 4096 -validity 10000 -dname "CN=T3 Code Fork"
cert_sha256="$(keytool -exportcert -keystore t3-fork-android.p12 -storetype PKCS12 \
  -storepass:env FORK_ANDROID_KEYSTORE_PASSWORD -alias t3-fork | sha256 | cut -d' ' -f1)"
gh api -X PUT repos/scuttletoby/t3code/environments/fork-android-release \
  --input - <<<'{"deployment_branch_policy":{"protected_branches":false,"custom_branch_policies":true}}'
gh api -X POST repos/scuttletoby/t3code/environments/fork-android-release/deployment-branch-policies \
  -f name=main -f type=branch
base64 < t3-fork-android.p12 | tr -d '\n' | gh secret set FORK_ANDROID_KEYSTORE_BASE64 \
  -R scuttletoby/t3code --env fork-android-release
printf '%s' "$FORK_ANDROID_KEYSTORE_PASSWORD" | gh secret set FORK_ANDROID_KEYSTORE_PASSWORD \
  -R scuttletoby/t3code --env fork-android-release
gh variable set FORK_ANDROID_CERT_SHA256 -R scuttletoby/t3code --env fork-android-release --body "$cert_sha256"
unset FORK_ANDROID_KEYSTORE_PASSWORD
```

Then move `t3-fork-android.p12` to where the password is kept, and run the workflow once.

**Optional: approve each signing.** The owner can also add themselves as a required reviewer of the
Environment. Then every sign job waits until they approve it on the run page, which also stops a
re-run they did not mean:

```sh
gh api -X PUT repos/scuttletoby/t3code/environments/fork-android-release --input - <<EOF
{"deployment_branch_policy":{"protected_branches":false,"custom_branch_policies":true},
 "reviewers":[{"type":"User","id":$(gh api user --jq .id)}]}
EOF
```

**Changing the key** (only if it is lost or leaked): make a new one with the same commands; phones
must uninstall the fork app before they can install a build signed with it.

## Limits

- The fork app uses the same link scheme (`t3code://`) as the stock app: with both installed, Android
  asks which one opens a link. Verified web links do not verify for the fork's id, so they open in the
  browser or the stock app.
- Use [direct pairing](README.md#pair-a-phone). The workflow supplies no Clerk or relay configuration
  for T3 Connect and no Firebase file for push notifications. Use the store app for [alerts from a fork
  desktop or standalone host](README.md#pair-a-phone).
- Android only; an iPhone build needs an Apple developer account.
