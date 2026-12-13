"""The fork's Android phone build (#879): every decision fork-mobile-android.yml makes, in one place.

    plan        --event E --ref R --sha S [--main-tip T]   the build's numbers, as GITHUB_OUTPUT lines
    prepare     --android-dir D --app-name N       after `expo prebuild`: names the app, checks OTA is off
    verify-apk  --badging F --xmltree F --application-id A --version-code N --version-name-suffix X --label L
    cert-sha256 --keystore K --alias A --pass-env V   the key's certificate SHA-256 (keytool)
    sign        --build-tools D --unsigned U --out O --alias A --pass-env V --expected-sha256 H
                (--keystore K | --keystore-base64-env V) --application-id A --version-code N
                --version-name-suffix X --label L

The fork's build installs next to the stock T3 Code app: its own application id (the stock id plus
`.fork`), its own name, over-the-air updates off, and the fork's own signing key. A dispatch builds only
the current tip of main. `sign` aligns, signs and verifies: one signer, a v2 (or newer) signature, the
pinned certificate, and the APK's own merged manifest with updates off; anything else is refused and
leaves no signed file. A keystore given as base64 is written to a private
temporary folder and removed whatever happens. Standard library only.

    python3 -I .github/scripts/fork-android.py <command> ...
"""

import argparse
import base64
import datetime
import hashlib
import os
import pathlib
import re
import shutil
import subprocess
import sys
import tempfile
import xml.etree.ElementTree as ET

STOCK_APPLICATION_ID = "com.t3tools.t3code"
APPLICATION_ID = STOCK_APPLICATION_ID + ".fork"
APP_NAME = "T3 Code Fork"
# Version codes count minutes from here: every later build is higher, so a phone takes it as an
# update, and the largest Android allows (2100000000) is about 4000 years away.
EPOCH = datetime.datetime(2026, 1, 1, tzinfo=datetime.timezone.utc)
MAX_VERSION_CODE = 2_100_000_000
ANDROID_NS = "{http://schemas.android.com/apk/res/android}"
UPDATES_PREFIX = "expo.modules.updates."


class Refused(Exception):
    pass


def plan(event, ref, sha, main_tip=None, now=None):
    """The build's numbers. A dispatch builds the current tip of main only, the daily run main's commit
    it started on, a pull request its head.

    `main_tip` is main's tip read when the plan runs, not when the run was made: "re-run all jobs" of an
    old dispatch keeps the old commit but gets a new, higher version code, which phones would install as
    an update over newer code. Two dispatches of the same tip build the same code, and the workflow runs
    dispatches one at a time, so each plan is minutes after the last."""
    if not re.fullmatch(r"[0-9a-f]{40}", sha or ""):
        raise Refused(f"commit {sha or '(none)'} is not a full commit SHA")
    if event == "workflow_dispatch":
        if ref != "refs/heads/main":
            raise Refused(f"a dispatch builds main only, not {ref or '(no ref)'}")
        if sha != main_tip:
            raise Refused(f"commit {sha} is not the tip of main ({main_tip or 'unknown'}): dispatch a new run "
                          "on main instead of re-running an old one")
    elif event == "schedule":   # signed with a key thrown away with the run: no phone can take it as an update
        if ref != "refs/heads/main":
            raise Refused(f"the daily run builds main only, not {ref or '(no ref)'}")
    elif event != "pull_request":
        raise Refused(f"event {event or '(none)'} does not build the phone app")
    now = now or datetime.datetime.now(datetime.timezone.utc)
    minutes = int((now - EPOCH).total_seconds() // 60)
    if not 1 <= minutes <= MAX_VERSION_CODE:
        raise Refused(f"version code {minutes} is outside 1..{MAX_VERSION_CODE} (clock {now.isoformat()})")
    return {
        "application_id": APPLICATION_ID,
        "app_name": APP_NAME,
        "version_code": str(minutes),
        "version_name_suffix": f"-fork.{sha[:7]}",
        "sha": sha,
    }


def prepare(android_dir, app_name):
    """Names the app in the generated project and checks the manifest has over-the-air updates off."""
    android_dir = pathlib.Path(android_dir)
    strings = android_dir / "app/src/main/res/values/strings.xml"
    manifest = android_dir / "app/src/main/AndroidManifest.xml"
    for path in (strings, manifest):
        if not path.is_file():
            raise Refused(f"{path} is missing: run expo prebuild first")
    text = strings.read_text()
    pattern = re.compile(r'(<string name="app_name"[^>]*>)(.*?)(</string>)', re.S)
    if len(pattern.findall(text)) != 1:
        raise Refused(f"{strings} has no single app_name string")
    escaped = app_name.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;").replace("'", "\\'")
    strings.write_text(pattern.sub(lambda m: m.group(1) + escaped + m.group(3), text))
    root = ET.parse(manifest).getroot()
    # Only <application>'s own meta-data: expo-updates reads ENABLED there and nowhere else.
    metas = [(m.get(ANDROID_NS + "name", ""), m.get(ANDROID_NS + "value", ""))
             for m in (root.findall("application/meta-data") if root.tag == "manifest" else [])]
    # An early check only: the one that counts reads the built APK's merged manifest (verify_apk).
    return {"strings": str(strings), "updates_entries": updates_off(metas, manifest)}


def updates_off(metas, where):
    """`metas` are the (name, value) pairs of the meta-data directly under a manifest's <application>,
    the only ones expo-updates reads (a missing ENABLED there means on). expo-updates is in the app, so its
    ENABLED entry must be there exactly once and be false; no entry means its config moved, not that it
    is off. Returns how many updates entries there are."""
    updates = [(n, v) for n, v in metas if n.startswith(UPDATES_PREFIX)]
    enabled = [v for n, v in updates if n == UPDATES_PREFIX + "ENABLED"]
    if enabled != ["false"]:
        raise Refused(f"{where}: {UPDATES_PREFIX}ENABLED is {enabled or 'not set'}, not exactly ['false'] "
                      f"({len(metas)} meta-data, {len(updates)} updates entries read; "
                      "set T3CODE_MOBILE_UPDATES_ENABLED=0 for prebuild)")
    return len(updates)


def xmltree_metas(text):
    """The (name, value) pairs of the meta-data directly under <manifest><application> in `aapt2 dump
    xmltree --file AndroidManifest.xml` output; meta-data anywhere else (an activity's, a service's) is
    not read, as expo-updates does not read it. aapt2 indents an element deeper than its parent, so the
    indent gives each element's path. A value is what aapt2 compiled: a boolean prints bare (false), a
    string quoted ("false"); a reference or any other kind is kept as printed, so it never reads as false."""
    metas, current, path = [], None, []  # path: (indent, element name) from the root down
    for raw in text.splitlines():
        line = raw.strip()
        if line.startswith("E: "):
            indent = len(raw) - len(raw.lstrip())
            while path and path[-1][0] >= indent:
                path.pop()
            path.append((indent, line.split()[1]))
            current = {} if [name for _, name in path] == ["manifest", "application", "meta-data"] else None
            if current is not None:
                metas.append(current)
        elif line.startswith("A: ") and current is not None:
            attr = re.match(r"A: http://schemas\.android\.com/apk/res/android:(name|value)\(0x[0-9a-f]+\)=(.*)$",
                            line)
            if attr:
                value = re.sub(r' \(Raw: ".*"\)$', "", attr.group(2))
                if len(value) >= 2 and value[0] == value[-1] == '"':
                    value = value[1:-1]
                current[attr.group(1)] = value
    return [(m.get("name", ""), m.get("value")) for m in metas]


def badging_fields(text):
    package = re.search(r"^package: (.*)$", text, re.M)
    if not package:
        raise Refused("aapt2 badging has no package line")
    fields = dict(re.findall(r"(\w+)='([^']*)'", package.group(1)))
    label = re.search(r"^application-label:'([^']*)'$", text, re.M)
    fields["label"] = label.group(1) if label else None
    fields["debuggable"] = bool(re.search(r"^application-debuggable$", text, re.M))
    return fields


def verify_apk(badging, xmltree, application_id, version_code, version_name_suffix, label):
    """The APK (aapt2 badging and manifest xmltree) is the fork build: its id, code, `-fork.<sha7>` version
    name, label, not debuggable, and over-the-air updates off in the manifest it was really built with."""
    if not re.fullmatch(r"-fork\.[0-9a-f]{7}", version_name_suffix or ""):
        raise Refused(f"version name suffix {version_name_suffix!r} is not -fork.<7 hex digits>")
    fields = badging_fields(badging)
    problems = []
    if fields.get("name") != application_id:
        problems.append(f"package {fields.get('name')!r}, not {application_id!r}")
    if fields.get("versionCode") != str(version_code):
        problems.append(f"version code {fields.get('versionCode')!r}, not {str(version_code)!r}")
    name = fields.get("versionName") or ""
    if not name.endswith(version_name_suffix) or name == version_name_suffix:
        problems.append(f"version name {name!r} does not end with {version_name_suffix!r}")
    if fields["label"] != label:
        problems.append(f"label {fields['label']!r}, not {label!r}")
    if fields["debuggable"]:
        problems.append("the app is debuggable")
    if problems:
        raise Refused("the APK is not the fork build: " + "; ".join(problems))
    fields["updates_entries"] = updates_off(xmltree_metas(xmltree), "the APK's AndroidManifest.xml")
    return fields


def normal_sha256(value):
    digest = re.sub(r"[\s:]", "", value or "").lower()
    if not re.fullmatch(r"[0-9a-f]{64}", digest):
        raise Refused(f"{value!r} is not a SHA-256 digest")
    return digest


def verify_certs(text, expected):
    """apksigner verify --print-certs --verbose output: one signer, v2 or newer, the pinned certificate."""
    expected = normal_sha256(expected)
    if not re.search(r"^Verifies$", text, re.M):
        raise Refused("apksigner does not verify the APK")
    schemes = dict(re.findall(r"^Verified using (v[0-9.]+) scheme[^:]*: (true|false)$", text, re.M))
    if not any(schemes.get(v) == "true" for v in ("v2", "v3", "v3.1")):
        raise Refused(f"no v2 or newer signature (schemes {schemes or 'none'})")
    signers = re.search(r"^Number of signers: (\d+)$", text, re.M)
    if not signers or signers.group(1) != "1":
        raise Refused(f"{signers.group(1) if signers else 'no'} signers, not exactly one")
    # apksigner 37 prints the signer per scheme ("V3.0 Signer: certificate SHA-256 digest: ..."); older
    # ones print "Signer #1 certificate SHA-256 digest: ...". Every signer certificate printed must be
    # the pinned one.
    found = {normal_sha256(d) for d in re.findall(
        r"^(?:V[0-9.]+ )?Signer(?: #\d+)?:? certificate SHA-256 digest: ([0-9a-fA-F:]+)$", text, re.M)}
    if not found:
        raise Refused("apksigner printed no signer certificate SHA-256")
    if found != {expected}:
        raise Refused(f"signed with certificate {', '.join(sorted(found))}, not the fork's {expected}")
    return expected


def run(args, **kwargs):
    result = subprocess.run(args, capture_output=True, text=kwargs.pop("text", True), **kwargs)
    if result.returncode != 0:
        tail = (result.stderr or result.stdout or "")
        tail = tail.decode(errors="replace") if isinstance(tail, bytes) else tail
        raise Refused(f"{pathlib.Path(args[0]).name} failed ({result.returncode}): {tail.strip()[-2000:]}")
    return result.stdout


def cert_sha256(keystore, alias, pass_env, keytool="keytool"):
    if not os.environ.get(pass_env):
        raise Refused(f"{pass_env} is not set")
    der = run([keytool, "-exportcert", "-keystore", str(keystore), "-storetype", "PKCS12",
               "-alias", alias, "-storepass:env", pass_env], text=False)
    if not der:
        raise Refused("keytool gave no certificate")
    return hashlib.sha256(der).hexdigest()


def newest_build_tools(android_home):
    root = pathlib.Path(android_home or "") / "build-tools"
    dirs = [p for p in root.glob("*") if (p / "apksigner").is_file() and (p / "zipalign").is_file()]
    if not dirs:
        raise Refused(f"no Android build-tools with apksigner and zipalign under {root}")
    return max(dirs, key=lambda p: [int(x) if x.isdigit() else -1 for x in re.split(r"[.-]", p.name)])


def sign(build_tools, unsigned, out, alias, pass_env, expected_sha256, application_id, version_code,
         version_name_suffix, label, keystore=None, keystore_base64_env=None):
    """Aligns, signs and verifies `unsigned` into `out`. `out` exists only when every check passed."""
    tools = pathlib.Path(build_tools)
    expected = normal_sha256(expected_sha256)
    if not os.environ.get(pass_env):
        raise Refused(f"{pass_env} is not set")
    if (keystore is None) == (keystore_base64_env is None):
        raise Refused("give exactly one of --keystore and --keystore-base64-env")
    out = pathlib.Path(out)
    out.unlink(missing_ok=True)
    work = pathlib.Path(tempfile.mkdtemp(prefix="fork-android-sign-"))
    try:
        os.chmod(work, 0o700)
        if keystore_base64_env is not None:
            encoded = os.environ.get(keystore_base64_env, "")
            if not encoded.strip():
                raise Refused(f"{keystore_base64_env} is not set")
            try:
                data = base64.b64decode("".join(encoded.split()), validate=True)
            except ValueError as error:
                raise Refused(f"{keystore_base64_env} is not base64: {error}") from None
            keystore = work / "fork.p12"
            fd = os.open(keystore, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(fd, "wb") as f:
                f.write(data)
        aligned, signed = work / "aligned.apk", work / "signed.apk"
        # -P 16: native libraries aligned to 16 KB pages, which Android 15+ devices may need.
        run([str(tools / "zipalign"), "-P", "16", "-f", "4", str(unsigned), str(aligned)])
        run([str(tools / "apksigner"), "sign", "--ks", str(keystore), "--ks-type", "PKCS12",
             "--ks-pass", f"env:{pass_env}", "--ks-key-alias", alias, "--out", str(signed), str(aligned)])
        verify_certs(run([str(tools / "apksigner"), "verify", "--print-certs", "--verbose", str(signed)]),
                     expected)
        verify_apk(run([str(tools / "aapt2"), "dump", "badging", str(signed)]),
                   run([str(tools / "aapt2"), "dump", "xmltree", "--file", "AndroidManifest.xml", str(signed)]),
                   application_id, version_code, version_name_suffix, label)
        shutil.move(str(signed), str(out))
        return {"out": str(out), "sha256": hashlib.sha256(out.read_bytes()).hexdigest(), "certificate": expected}
    finally:
        shutil.rmtree(work, ignore_errors=True)


def main(argv=None):
    parser = argparse.ArgumentParser(prog="fork-android.py", description=__doc__.split("\n")[0])
    sub = parser.add_subparsers(dest="command", required=True)
    p = sub.add_parser("plan")
    p.add_argument("--event", required=True)
    p.add_argument("--ref", default="")
    p.add_argument("--sha", required=True)
    p.add_argument("--main-tip", default="", help="main's tip now (git ls-remote); a dispatch must build it")
    p = sub.add_parser("prepare")
    p.add_argument("--android-dir", required=True)
    p.add_argument("--app-name", required=True)
    for name in ("verify-apk", "sign"):
        p = sub.add_parser(name)
        p.add_argument("--application-id", required=True)
        p.add_argument("--version-code", required=True)
        p.add_argument("--version-name-suffix", required=True)
        p.add_argument("--label", required=True)
        if name == "verify-apk":
            p.add_argument("--badging", required=True)
            p.add_argument("--xmltree", required=True)
    p.add_argument("--build-tools", required=True)
    p.add_argument("--unsigned", required=True)
    p.add_argument("--out", required=True)
    p.add_argument("--alias", required=True)
    p.add_argument("--pass-env", required=True)
    p.add_argument("--expected-sha256", required=True)
    p.add_argument("--keystore")
    p.add_argument("--keystore-base64-env")
    p = sub.add_parser("cert-sha256")
    p.add_argument("--keystore", required=True)
    p.add_argument("--alias", required=True)
    p.add_argument("--pass-env", required=True)
    p = sub.add_parser("build-tools")
    p.add_argument("--android-home", default=os.environ.get("ANDROID_HOME", ""))
    args = parser.parse_args(argv)
    try:
        if args.command == "plan":
            for key, value in plan(args.event, args.ref, args.sha, main_tip=args.main_tip).items():
                print(f"{key}={value}")
        elif args.command == "prepare":
            result = prepare(args.android_dir, args.app_name)
            print(f"named the app {args.app_name!r} in {result['strings']}; "
                  f"{result['updates_entries']} updates entries, ENABLED=false (the APK check reads the built one)")
        elif args.command == "verify-apk":
            fields = verify_apk(pathlib.Path(args.badging).read_text(), pathlib.Path(args.xmltree).read_text(),
                                args.application_id, args.version_code, args.version_name_suffix, args.label)
            print(f"ok: {fields['name']} {fields.get('versionCode')} {fields.get('versionName')} {fields['label']!r}, "
                  f"{fields['updates_entries']} updates entries, updates off")
        elif args.command == "cert-sha256":
            print(cert_sha256(args.keystore, args.alias, args.pass_env))
        elif args.command == "build-tools":
            print(newest_build_tools(args.android_home))
        else:
            result = sign(args.build_tools, args.unsigned, args.out, args.alias, args.pass_env, args.expected_sha256,
                          args.application_id, args.version_code, args.version_name_suffix, args.label,
                          keystore=args.keystore,
                          keystore_base64_env=args.keystore_base64_env)
            print(f"signed {result['out']}: sha256 {result['sha256']}, certificate {result['certificate']}")
    except Refused as error:
        print(f"::error::fork-android: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
