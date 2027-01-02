// A Claude sign-in that has run out, renewed into the keychain of Free time by the job as it is set up,
// against a made-up service under the real names. No real sign-in is used.
import * as NodeChildProcess from "node:child_process";
import * as NodeFS from "node:fs";

import { act, bash, end, expect, FREE, press, put, root, say, setup, sh, wait } from "./lib.mjs";

const node = "/opt/lab/bin/node";
const names = ["platform.claude.com", "console.anthropic.com", "api.anthropic.com"];
say(
  "tls",
  bash(
    `sudo mkdir -p /opt/lab/tls; cd /opt/lab/tls; O=$(ls /opt/homebrew/opt/openssl@3/bin/openssl | head -1); sudo $O req -x509 -newkey rsa:2048 -nodes -keyout ca.key -out ca.pem -days 2 -subj "/CN=lab ca" -addext basicConstraints=critical,CA:TRUE -addext keyUsage=critical,keyCertSign 2>/dev/null; sudo $O req -newkey rsa:2048 -nodes -keyout s.key -out s.csr -subj /CN=lab 2>/dev/null; printf 'subjectAltName=${names.map((n) => `DNS:${n}`).join(",")}\nextendedKeyUsage=serverAuth\n' | sudo tee ext >/dev/null; sudo $O x509 -req -in s.csr -CA ca.pem -CAkey ca.key -CAcreateserial -out s.pem -days 2 -extfile ext 2>&1 | tail -1; sudo chmod 644 ca.pem s.pem`,
  ).text,
);
const service = NodeChildProcess.spawn(
  "sudo",
  [
    node,
    "-e",
    `import("/opt/lab/model.mjs").then(m=>m.serve(443,{key:require("fs").readFileSync("/opt/lab/tls/s.key"),cert:require("fs").readFileSync("/opt/lab/tls/s.pem")}))`,
  ],
  { stdio: "inherit" },
);
bash(`printf '${names.map((n) => `127.0.0.1 ${n}`).join("\\n")}\n' | sudo tee -a /etc/hosts`);
await wait(1000);
const folder = "/Users/Shared/lab-signin/secret";
put(`${folder}/plan.txt`);
const done = setup(folder, { freeTime: [node, "/opt/lab/signin-free.mjs"] });
expect("setup", done.ok, done.raw);
const round = async (name) => {
  const r = press("start");
  expect(`${name}: the job starts`, r.ok && r.running, r.raw);
  let log = "";
  for (let i = 0; i < 90 && !log.includes("FINISHED"); i++) {
    await wait(1000);
    log = root("cat", `/Users/${FREE}/free-time.log`).out;
  }
  console.log(log);
  expect(`${name}: stop`, press("stop").ok);
  const line = /RESULT (\{.*\})/.exec(log)?.[1];
  return line === undefined ? {} : JSON.parse(line);
};
const first = await round("first start");
expect("control: the service answers under the real name", first.control === true);
expect(
  "a session of its own, with its own keychain",
  first.keychains?.includes(`/Users/${FREE}/Library/Keychains/login.keychain-db`),
  first.keychains,
);
expect(
  "before: the keychain holds the run-out sign-in, no file does",
  first.before === "CANARY-old" && first.file === false,
);
expect("Claude works", first.code === 0, first.text);
expect("it sent the renewed sign-in, not the old one", first.sent === "CANARY-renewed", first.sent);
expect("the keychain holds the renewed one", first.after === "CANARY-renewed", first.after);
expect("and no file does", first.fileAfter === false);
const second = await round("started again");
expect(
  "after a new start it is still there",
  second.before === "CANARY-renewed" && second.code === 0 && second.sent === "CANARY-renewed",
  JSON.stringify(second),
);
expect(
  "the person's account cannot read that keychain",
  !sh("cat", [`/Users/${FREE}/Library/Keychains/login.keychain-db`]).out,
);
root("kill", String(service.pid));
bash("sudo sed -i '' '/^127.0.0.1 .*\\(claude\\|anthropic\\)/d' /etc/hosts");
expect("undo", act("undo").ok && !NodeFS.existsSync(`/Users/${FREE}`));
end();
