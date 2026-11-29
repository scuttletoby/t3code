#!/usr/bin/env python3
"""Tests of fork-android.py and the shape of fork-mobile-android.yml (#879): the build's numbers, the
generated project's checks, the APK and certificate checks, signing with fake Android tools (no SDK
needed), and the workflow rules: secrets only in the sign job, which runs no package code, a dispatch
only on main. Run: python3 <this>. Needs PyYAML."""
import datetime, importlib.util, json, os, pathlib, re, stat, subprocess, sys, tempfile, textwrap, unittest

import yaml

sys.dont_write_bytecode = True
HERE = pathlib.Path(__file__).resolve().parent
SCRIPT = HERE / "fork-android.py"
INIT = HERE / "fork-android.init.gradle"
WORKFLOW = HERE.parent / "workflows" / "fork-mobile-android.yml"
_spec = importlib.util.spec_from_file_location("fork_android", SCRIPT)
fa = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(fa)

SHA = "0123456789abcdef0123456789abcdef01234567"
CERT = "ab" * 32
NOW = datetime.datetime(2026, 11, 29, 12, 30, tzinfo=datetime.timezone.utc)


def badging(name=fa.APPLICATION_ID, code="475710", label=fa.APP_NAME, debuggable=False):
    return (f"package: name='{name}' versionCode='{code}' versionName='2.4.0-fork.0123456' "
            "platformBuildVersionName='15' compileSdkVersion='35'\n"
            "sdkVersion:'24'\n"
            f"application-label:'{label}'\n"
            + ("application-debuggable\n" if debuggable else "")
            + "native-code: 'arm64-v8a'\n")


def certs(sha=CERT, signers=1, v2="true", v3="true", verifies=True):
    lines = (["Verifies"] if verifies else []) + [
        "Verified using v1 scheme (JAR signing): false",
        f"Verified using v2 scheme (APK Signature Scheme v2): {v2}",
        f"Verified using v3 scheme (APK Signature Scheme v3): {v3}",
        "Verified using v4 scheme (APK Signature Scheme v4): false",
        f"Number of signers: {signers}",
    ]
    for i in range(1, signers + 1):
        lines += [f"Signer #{i} certificate DN: CN=fork", f"Signer #{i} certificate SHA-256 digest: {sha}",
                  f"Signer #{i} certificate SHA-1 digest: {'cd' * 20}"]
    return "\n".join(lines) + "\n"


class Plan(unittest.TestCase):
    def test_a_dispatch_on_main_builds_the_fork_id_with_minutes_since_2026(self):
        out = fa.plan("workflow_dispatch", "refs/heads/main", SHA, now=NOW)
        minutes = int((NOW - fa.EPOCH).total_seconds() // 60)
        self.assertEqual(out, {"application_id": "com.t3tools.t3code.fork", "app_name": "T3 Code Fork",
                               "version_code": str(minutes), "version_name_suffix": "-fork.0123456", "sha": SHA})

    def test_a_later_build_has_a_higher_version_code(self):
        a = fa.plan("pull_request", "refs/pull/1/merge", SHA, now=NOW)
        b = fa.plan("pull_request", "refs/pull/1/merge", SHA, now=NOW + datetime.timedelta(minutes=1))
        self.assertGreater(int(b["version_code"]), int(a["version_code"]))

    def test_a_dispatch_on_another_branch_or_tag_is_refused(self):
        for ref in ("refs/heads/feature", "refs/tags/main", "main", ""):
            with self.subTest(ref=ref), self.assertRaisesRegex(fa.Refused, "main only"):
                fa.plan("workflow_dispatch", ref, SHA, now=NOW)

    def test_other_events_and_short_shas_are_refused(self):
        with self.assertRaisesRegex(fa.Refused, "does not build"):
            fa.plan("push", "refs/heads/main", SHA, now=NOW)
        with self.assertRaisesRegex(fa.Refused, "full commit"):
            fa.plan("pull_request", "", SHA[:7], now=NOW)

    def test_a_clock_before_2026_is_refused(self):
        with self.assertRaisesRegex(fa.Refused, "outside"):
            fa.plan("pull_request", "", SHA, now=fa.EPOCH)

    def test_the_cli_prints_output_lines(self):
        r = subprocess.run([sys.executable, "-I", str(SCRIPT), "plan", "--event", "pull_request", "--sha", SHA],
                           capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual({l.split("=", 1)[0] for l in r.stdout.splitlines()},
                         {"application_id", "app_name", "version_code", "version_name_suffix", "sha"})
        r = subprocess.run([sys.executable, "-I", str(SCRIPT), "plan", "--event", "workflow_dispatch",
                            "--ref", "refs/heads/x", "--sha", SHA], capture_output=True, text=True)
        self.assertEqual((r.returncode, r.stdout), (1, ""))
        self.assertIn("::error::fork-android: a dispatch builds main only", r.stderr)


MANIFEST = """<manifest xmlns:android="http://schemas.android.com/apk/res/android">
  <application android:name=".MainApplication">
{meta}
  </application>
</manifest>
"""
STRINGS = """<resources>
  <string name="app_name">T3 Code</string>
  <string name="expo_system_ui_user_interface_style" translatable="false">automatic</string>
</resources>
"""


class Prepare(unittest.TestCase):
    def project(self, meta, strings=STRINGS):
        root = pathlib.Path(tempfile.mkdtemp())
        self.addCleanup(lambda: __import__("shutil").rmtree(root))
        (root / "app/src/main/res/values").mkdir(parents=True)
        (root / "app/src/main/res/values/strings.xml").write_text(strings)
        (root / "app/src/main/AndroidManifest.xml").write_text(MANIFEST.format(meta=meta))
        return root

    def meta(self, enabled):
        return ('    <meta-data android:name="expo.modules.updates.EXPO_UPDATE_URL" android:value="https://u.expo.dev/x"/>\n'
                f'    <meta-data android:name="expo.modules.updates.ENABLED" android:value="{enabled}"/>')

    def test_names_the_app_and_keeps_the_other_strings(self):
        root = self.project(self.meta("false"))
        self.assertEqual(fa.prepare(root, "T3 Code Fork")["updates_entries"], 2)
        text = (root / "app/src/main/res/values/strings.xml").read_text()
        self.assertIn('<string name="app_name">T3 Code Fork</string>', text)
        self.assertIn("expo_system_ui_user_interface_style", text)

    def test_running_it_again_gives_the_same_project(self):
        root = self.project(self.meta("false"))
        fa.prepare(root, "T3 Code Fork")
        first = (root / "app/src/main/res/values/strings.xml").read_text()
        fa.prepare(root, "T3 Code Fork")
        self.assertEqual((root / "app/src/main/res/values/strings.xml").read_text(), first)

    def test_updates_on_or_unset_is_refused(self):
        for meta in (self.meta("true"),
                     '    <meta-data android:name="expo.modules.updates.EXPO_UPDATE_URL" android:value="x"/>'):
            with self.subTest(meta=meta), self.assertRaisesRegex(fa.Refused, "ENABLED"):
                fa.prepare(self.project(meta), "T3 Code Fork")

    def test_no_updates_module_needs_nothing_turned_off(self):
        self.assertEqual(fa.prepare(self.project(""), "T3 Code Fork")["updates_entries"], 0)

    def test_a_missing_project_or_app_name_is_refused(self):
        with self.assertRaisesRegex(fa.Refused, "prebuild first"):
            fa.prepare(pathlib.Path(tempfile.gettempdir()) / "no-such-android-dir", "x")
        with self.assertRaisesRegex(fa.Refused, "no single app_name"):
            fa.prepare(self.project(self.meta("false"), strings="<resources/>"), "x")

    def test_the_name_is_escaped_for_android(self):
        root = self.project(self.meta("false"))
        fa.prepare(root, "A & B's <x>")
        self.assertIn(r"A &amp; B\'s &lt;x&gt;", (root / "app/src/main/res/values/strings.xml").read_text())


class VerifyApk(unittest.TestCase):
    def test_the_fork_build_passes(self):
        self.assertEqual(fa.verify_apk(badging(), fa.APPLICATION_ID, "475710", fa.APP_NAME)["name"], fa.APPLICATION_ID)

    def test_the_stock_id_a_wrong_code_a_wrong_label_or_debuggable_is_refused(self):
        for text, reason in ((badging(name=fa.STOCK_APPLICATION_ID), "package"), (badging(code="1"), "version code"),
                             (badging(label="T3 Code"), "label"), (badging(debuggable=True), "debuggable")):
            with self.subTest(reason=reason), self.assertRaisesRegex(fa.Refused, reason):
                fa.verify_apk(text, fa.APPLICATION_ID, "475710", fa.APP_NAME)

    def test_no_package_line_is_refused(self):
        with self.assertRaisesRegex(fa.Refused, "no package line"):
            fa.verify_apk("ERROR: dump failed\n", fa.APPLICATION_ID, "1", fa.APP_NAME)


class VerifyCerts(unittest.TestCase):
    def test_one_signer_v2_and_the_pinned_cert_pass_in_any_digest_spelling(self):
        spelled = ":".join(CERT.upper()[i:i + 2] for i in range(0, 64, 2))
        self.assertEqual(fa.verify_certs(certs(), spelled), CERT)
        self.assertEqual(fa.verify_certs(certs(v2="false"), CERT), CERT)  # v3 alone is newer than v2

    def test_refusals(self):
        for text, reason in ((certs(sha="cd" * 32), "not the fork's"), (certs(signers=2), "not exactly one"),
                             (certs(v2="false", v3="false"), "no v2"), (certs(verifies=False), "does not verify"),
                             (certs(signers=0), "not exactly one")):
            with self.subTest(reason=reason), self.assertRaisesRegex(fa.Refused, reason):
                fa.verify_certs(text, CERT)
        for bad in ("", "abc", "zz" * 32):
            with self.subTest(expected=bad), self.assertRaisesRegex(fa.Refused, "not a SHA-256"):
                fa.verify_certs(certs(), bad)


FAKE_TOOL = """#!{python}
import json, os, pathlib, shutil, stat, sys
log = pathlib.Path(os.environ["FAKE_LOG"])
args = sys.argv[1:]
entry = {{"tool": pathlib.Path(sys.argv[0]).name, "args": args}}
if entry["tool"] == "apksigner" and args[0] == "sign":
    ks = pathlib.Path(args[args.index("--ks") + 1])
    entry["ks_mode"] = oct(stat.S_IMODE(ks.stat().st_mode))
    entry["ks_bytes"] = ks.read_bytes().decode()
    entry["password_set"] = bool(os.environ.get(args[args.index("--ks-pass") + 1].split(":", 1)[1]))
with log.open("a") as f:
    f.write(json.dumps(entry) + "\\n")
if entry["tool"] == "zipalign":
    shutil.copy(args[-2], args[-1])
elif entry["tool"] == "apksigner" and args[0] == "sign":
    shutil.copy(args[-1], args[args.index("--out") + 1])
elif entry["tool"] == "apksigner":
    sys.stdout.write(os.environ["FAKE_CERTS"])
elif entry["tool"] == "aapt2":
    sys.stdout.write(os.environ["FAKE_BADGING"])
sys.exit(int(os.environ.get("FAKE_EXIT_" + entry["tool"].upper(), "0")))
"""


class Sign(unittest.TestCase):
    def setUp(self):
        self.root = pathlib.Path(tempfile.mkdtemp())
        self.addCleanup(lambda: __import__("shutil").rmtree(self.root))
        self.tools = self.root / "sdk/build-tools/35.0.0"
        self.tools.mkdir(parents=True)
        for name in ("zipalign", "apksigner", "aapt2"):
            path = self.tools / name
            path.write_text(FAKE_TOOL.format(python=sys.executable))
            path.chmod(0o755)
        (self.root / "sdk/build-tools/9.0.0").mkdir()  # older and incomplete: never picked
        self.unsigned = self.root / "app-release-unsigned.apk"
        self.unsigned.write_bytes(b"apk bytes")
        self.out = self.root / "out/fork.apk"
        self.out.parent.mkdir()
        self.log = self.root / "log.jsonl"
        self.env = {"FAKE_LOG": str(self.log), "FAKE_CERTS": certs(), "FAKE_BADGING": badging(),
                    "KS_PASS": "secret-pass", "KS_B64": "a2V5IGJ5dGVz"}  # "key bytes"
        self.old_env = dict(os.environ)
        os.environ.update(self.env)
        self.addCleanup(lambda: (os.environ.clear(), os.environ.update(self.old_env)))

    def sign(self, **overrides):
        kwargs = dict(build_tools=self.tools, unsigned=self.unsigned, out=self.out, alias="t3-fork", pass_env="KS_PASS",
                      expected_sha256=CERT, application_id=fa.APPLICATION_ID, version_code="475710",
                      label=fa.APP_NAME, keystore_base64_env="KS_B64")
        kwargs.update(overrides)
        return fa.sign(**kwargs)

    def calls(self):
        return [json.loads(l) for l in self.log.read_text().splitlines()]

    def temp_sign_dirs(self):
        return list(pathlib.Path(tempfile.gettempdir()).glob("fork-android-sign-*"))

    def test_aligns_signs_and_verifies_with_the_key_written_private_and_removed(self):
        before = set(self.temp_sign_dirs())
        result = self.sign()
        self.assertEqual(self.out.read_bytes(), b"apk bytes")
        self.assertEqual(result["certificate"], CERT)
        calls = self.calls()
        self.assertEqual([(c["tool"], c["args"][0]) for c in calls],
                         [("zipalign", "-P"), ("apksigner", "sign"), ("apksigner", "verify"), ("aapt2", "dump")])
        self.assertEqual(calls[0]["args"][:4], ["-P", "16", "-f", "4"])
        sign = calls[1]
        self.assertEqual((sign["ks_mode"], sign["ks_bytes"], sign["password_set"]), ("0o600", "key bytes", True))
        self.assertIn("env:KS_PASS", sign["args"])
        self.assertNotIn("secret-pass", json.dumps(calls))  # the password never on a command line
        self.assertEqual(set(self.temp_sign_dirs()), before)

    def test_a_wrong_certificate_leaves_no_signed_file_and_no_key(self):
        os.environ["FAKE_CERTS"] = certs(sha="cd" * 32)
        before = set(self.temp_sign_dirs())
        with self.assertRaisesRegex(fa.Refused, "not the fork's"):
            self.sign()
        self.assertFalse(self.out.exists())
        self.assertEqual(set(self.temp_sign_dirs()), before)

    def test_an_old_signed_file_from_an_earlier_run_is_removed_first(self):
        self.out.write_bytes(b"old")
        os.environ["FAKE_BADGING"] = badging(name=fa.STOCK_APPLICATION_ID)
        with self.assertRaisesRegex(fa.Refused, "package"):
            self.sign()
        self.assertFalse(self.out.exists())

    def test_a_failing_tool_is_refused_with_its_output(self):
        os.environ["FAKE_EXIT_ZIPALIGN"] = "3"
        with self.assertRaisesRegex(fa.Refused, r"zipalign failed \(3\)"):
            self.sign()
        self.assertFalse(self.out.exists())

    def test_missing_or_broken_secrets_are_refused_before_any_tool_runs(self):
        for env, value, reason in (("KS_PASS", "", "KS_PASS is not set"), ("KS_B64", "", "KS_B64 is not set"),
                                   ("KS_B64", "not base64!", "not base64")):
            with self.subTest(env=env, value=value):
                os.environ.update(self.env)
                os.environ[env] = value
                with self.assertRaisesRegex(fa.Refused, reason):
                    self.sign()
                self.assertFalse(self.log.exists())

    def test_exactly_one_keystore_source(self):
        with self.assertRaisesRegex(fa.Refused, "exactly one"):
            self.sign(keystore=self.root / "k.p12")
        with self.assertRaisesRegex(fa.Refused, "exactly one"):
            self.sign(keystore_base64_env=None)

    def test_a_keystore_file_is_used_as_it_is(self):
        key = self.root / "check.p12"
        key.write_bytes(b"file key")
        key.chmod(0o600)
        self.sign(keystore=key, keystore_base64_env=None)
        self.assertEqual(self.calls()[1]["ks_bytes"], "file key")
        self.assertTrue(key.exists())

    def test_the_newest_complete_build_tools_are_picked(self):
        newer = self.root / "sdk/build-tools/36.1.0"
        newer.mkdir()
        for name in ("zipalign", "apksigner"):
            (newer / name).write_text("")
        self.assertEqual(fa.newest_build_tools(self.root / "sdk"), newer)
        with self.assertRaisesRegex(fa.Refused, "no Android build-tools"):
            fa.newest_build_tools(self.root / "none")


def walk(value):
    if isinstance(value, dict):
        for v in value.values():
            yield from walk(v)
    elif isinstance(value, list):
        for v in value:
            yield from walk(v)
    else:
        yield str(value)


class WorkflowShape(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.wf = yaml.safe_load(WORKFLOW.read_text())
        cls.jobs = cls.wf["jobs"]

    def test_triggers_are_a_dispatch_and_pull_requests_changing_the_build(self):
        on = self.wf[True]
        self.assertEqual(set(on), {"workflow_dispatch", "pull_request"})
        self.assertEqual(set(on["pull_request"]["paths"]),
                         {".github/workflows/fork-mobile-android.yml", ".github/scripts/fork-android.*"})

    def test_the_token_only_reads(self):
        self.assertEqual(self.wf["permissions"], {"contents": "read"})
        # A job may only narrow it (outside_pr: none at all).
        self.assertEqual({n: j["permissions"] for n, j in self.jobs.items() if "permissions" in j}, {"outside_pr": {}})

    def test_secrets_and_variables_only_in_the_sign_step(self):
        for name, job in self.jobs.items():
            for i, step in enumerate(job.get("steps", [])):
                text = "\n".join(walk(step))
                if (name, step.get("name")) == ("sign", "Sign and verify"):
                    self.assertEqual(re.findall(r"\b(secrets|vars)\.(\w+)", text),
                                     [("secrets", "FORK_ANDROID_KEYSTORE_BASE64"),
                                      ("secrets", "FORK_ANDROID_KEYSTORE_PASSWORD"),
                                      ("vars", "FORK_ANDROID_CERT_SHA256")])
                else:
                    self.assertNotRegex(text, r"\b(secrets|vars)\.", f"{name} step {i}")
            self.assertNotRegex("\n".join(walk({k: v for k, v in job.items() if k != "steps"})),
                                r"\b(secrets|vars)\.", name)

    def test_only_the_sign_job_has_the_environment_and_it_runs_only_on_a_dispatch(self):
        self.assertEqual({n for n, j in self.jobs.items() if "environment" in j}, {"sign"})
        self.assertEqual(self.jobs["sign"]["environment"], "fork-android-release")
        self.assertTrue(self.jobs["sign"]["if"].strip().endswith("&& (github.event_name == 'workflow_dispatch') }}"))
        self.assertTrue(self.jobs["sign_check"]["if"].strip().endswith("&& (github.event_name == 'pull_request') }}"))

    def test_the_signing_jobs_run_no_package_code(self):
        allowed_uses = re.compile(r"actions/(download|upload)-artifact@[0-9a-f]{40}")
        package_code = re.compile(r"\b(vp|pnpm|npm|npx|node|bun|gradlew|expo|make)\b|apps/|packages/")
        for name in ("sign", "sign_check"):
            job = self.jobs[name]
            self.assertEqual(set(job["needs"]), {"plan", "build"}, name)
            for step in job["steps"]:
                if "uses" in step:
                    self.assertRegex(step["uses"], allowed_uses, name)
                    continue
                run = step["run"]
                if "git init" in run:
                    self.assertEqual(step["env"]["SPARSE"], "/.github/scripts/", name)
                    continue
                self.assertNotRegex(run, package_code, f"{name}: {step['name']}")
                for script in re.findall(r"\.github/scripts/[\w.-]+", run):
                    self.assertEqual(script, ".github/scripts/fork-android.py", name)

    def test_the_build_job_uses_the_init_script_and_sets_what_it_reads(self):
        build = self.jobs["build"]
        runs = "\n".join(s.get("run", "") for s in build["steps"])
        self.assertIn('--init-script "$GITHUB_WORKSPACE/.github/scripts/fork-android.init.gradle" :app:assembleRelease',
                      runs)
        read = set(re.findall(r"forkSetting\('(\w+)'\)", INIT.read_text()))
        self.assertEqual(read, {"FORK_ANDROID_APPLICATION_ID", "FORK_ANDROID_VERSION_CODE",
                                "FORK_ANDROID_VERSION_NAME_SUFFIX"})
        self.assertLessEqual(read, set(build["env"]))
        self.assertEqual((build["env"]["APP_VARIANT"], build["env"]["T3CODE_MOBILE_UPDATES_ENABLED"]),
                         ("production", "0"))
        deps = next(s for s in build["steps"] if s.get("uses") == "./.github/actions/fork-setup-ci-deps")
        self.assertEqual(deps["with"]["cache-node-modules"], "false")

    def test_the_plan_outputs_are_the_plan(self):
        out = fa.plan("pull_request", "", SHA, now=NOW)
        self.assertEqual(set(self.jobs["plan"]["outputs"]), set(out))
        for key in self.jobs["plan"]["outputs"]:
            self.assertEqual(self.jobs["plan"]["outputs"][key], "${{ steps.plan.outputs.%s }}" % key)

    def test_every_action_is_pinned_by_commit(self):
        for name, job in self.jobs.items():
            for step in job.get("steps", []):
                uses = step.get("uses")
                if uses and not uses.startswith("./"):
                    self.assertRegex(uses, r"^[\w.-]+/[\w.-]+@[0-9a-f]{40}$", name)


if __name__ == "__main__":
    unittest.main()
