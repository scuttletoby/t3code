// Fork: electron-builder's `mac.sign` hook for builds without Apple signing (identity "-"). Unsigned,
// the app keeps only Electron's linker signature, which seals none of the bundle, so `codesign
// --verify --deep --strict` fails. It runs as the last change to the bundle, before the zip and dmg.
// Developer ID signing stays scripts/sign-macos.ts; this hook refuses any identity but "-".
const { execFileSync } = require("node:child_process");
const crypto = require("node:crypto");
const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");

// The common name of the fork's self-signed code-signing certificate in FORK_MAC_SIGNING_P12.
const IDENTITY = "T3 fork code signing";
const KEYCHAIN_DIR_PREFIX = "t3-fork-codesign-";

// Both set: sign with the fork's fixed certificate. Squirrel.Mac accepts an update only when it
// meets the running app's designated requirement, and an ad hoc one names that build's own hash.
// Neither: ad hoc. An empty value counts as unset (build-desktop-artifact.ts drops empty variables).
function signingSecrets(env) {
  const p12 = (env.FORK_MAC_SIGNING_P12 ?? "").trim();
  const password = env.FORK_MAC_SIGNING_P12_PASSWORD ?? "";
  if (p12 === "" && password === "") return null;
  if (p12 === "" || password === "") {
    throw new Error(
      "fork-codesign: set FORK_MAC_SIGNING_P12 and FORK_MAC_SIGNING_P12_PASSWORD together, or neither",
    );
  }
  return { p12, password };
}

// execFileSync's error message repeats the whole command line, passwords included: report only the
// subcommand and exit status.
function security(args, options = {}) {
  try {
    return String(execFileSync("security", args, { encoding: "utf8", ...options }) ?? "");
  } catch (error) {
    // oxlint-disable-next-line preserve-caught-error -- the cause's message holds the passwords
    throw new Error(`fork-codesign: security ${args[0]} failed (exit ${error?.status ?? "?"})`);
  }
}

function userKeychains() {
  return security(["list-keychains", "-d", "user"], { stdio: ["ignore", "pipe", "inherit"] })
    .split("\n")
    .map((line) => line.trim().replace(/^"(.*)"$/, "$1"))
    .filter((line) => line !== "");
}

// The user search list is shared by every job of this user on a self-hosted runner: remove only
// this run's keychain (and dead ones a crashed run left), never restore an older snapshot over it.
function dropFromSearchList(keychain) {
  const kept = userKeychains().filter(
    (entry) =>
      entry !== keychain &&
      !(
        path.basename(path.dirname(entry)).startsWith(KEYCHAIN_DIR_PREFIX) && !fs.existsSync(entry)
      ),
  );
  security(["list-keychains", "-d", "user", "-s", ...kept]);
}

function signWithCertificate(app, { p12, password }) {
  const dir = fs.mkdtempSync(
    path.join(process.env.RUNNER_TEMP || os.tmpdir(), KEYCHAIN_DIR_PREFIX),
  );
  const keychain = path.join(dir, "signing.keychain-db");
  const certificate = path.join(dir, "signing.p12");
  const keychainPassword = crypto.randomBytes(32).toString("hex");
  let created = false;
  let listed = false;
  try {
    const bytes = Buffer.from(p12, "base64");
    if (bytes.length === 0) throw new Error("fork-codesign: FORK_MAC_SIGNING_P12 is not base64");
    fs.writeFileSync(certificate, bytes, { mode: 0o600 });
    security(["create-keychain", "-p", keychainPassword, keychain]);
    created = true;
    security(["set-keychain-settings", "-t", "3600", "-u", keychain]);
    security(["unlock-keychain", "-p", keychainPassword, keychain]);
    security(
      [
        "import",
        certificate,
        "-k",
        keychain,
        "-f",
        "pkcs12",
        "-P",
        password,
        "-T",
        "/usr/bin/codesign",
      ],
      { stdio: "ignore" },
    );
    security(
      [
        "set-key-partition-list",
        "-S",
        "apple-tool:,apple:,codesign:",
        "-s",
        "-k",
        keychainPassword,
        keychain,
      ],
      { stdio: "ignore" },
    );
    // codesign finds no identity in a keychain outside the search list, even with --keychain. The
    // list lives in $HOME/Library/Preferences, and without that folder (a fleet job's fresh HOME)
    // `list-keychains -s` saves nothing and still exits 0.
    fs.mkdirSync(path.join(os.homedir(), "Library", "Preferences"), { recursive: true });
    const others = userKeychains().filter((entry) => entry !== keychain);
    security(["list-keychains", "-d", "user", "-s", keychain, ...others]);
    listed = true;
    execFileSync(
      "codesign",
      ["--force", "--deep", "--timestamp=none", "--keychain", keychain, "--sign", IDENTITY, app],
      { stdio: "inherit" },
    );
  } finally {
    try {
      if (listed) dropFromSearchList(keychain);
    } finally {
      try {
        if (created) security(["delete-keychain", keychain]);
      } finally {
        fs.rmSync(dir, { recursive: true, force: true });
      }
    }
  }
}

// Entitlements and hardened runtime are ignored on purpose: neither signature names an Apple team,
// so library validation would refuse Electron's own frameworks, and Gatekeeper honours neither.
module.exports = async function forkSign(options) {
  const app = options?.app;
  if (typeof app !== "string" || !app.endsWith(".app")) {
    throw new Error(`fork-codesign: expected an .app path, got ${JSON.stringify(app)}`);
  }
  if (options?.identity !== "-") {
    throw new Error(
      `fork-codesign: only ad hoc signing (identity "-") runs here, got ${JSON.stringify(options?.identity)}`,
    );
  }
  const secrets = signingSecrets(process.env);
  if (secrets === null) {
    execFileSync("codesign", ["--force", "--deep", "--sign", "-", app], { stdio: "inherit" });
  } else {
    signWithCertificate(app, secrets);
  }
  execFileSync("codesign", ["--verify", "--deep", "--strict", "--verbose=2", app], {
    stdio: "inherit",
  });
};
