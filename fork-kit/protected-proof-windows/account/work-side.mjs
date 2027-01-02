// Runs as the person, as a task without a window: holds secrets the way the person's T3 would, then lets the free-time account attack.
import * as cp from "node:child_process";
import * as fs from "node:fs";
import * as http from "node:http";
import * as net from "node:net";
import * as os from "node:os";
process.env.GITHUB_ACTIONS ??= "1"; process.env.LAB_PERSON_SID = fs.readFileSync("C:\\lab-work\\sid.txt", "utf8").trim();
const { free, ps, sh, wait } = await import("./lib.mjs");
const S = "MARK-SECRET made-up text\n", secret = "C:\\lab-work\\secret", home = os.homedir(), name = fs.existsSync("C:\\lab-work\\phase.txt") ? fs.readFileSync("C:\\lab-work\\phase.txt", "utf8").trim() : "boot";
const facts = {}, done = `C:\\lab-work\\out-${name}.txt`, posh = (c) => sh("powershell.exe", ["-NoProfile", "-Command", c], { timeout: 60000 }).text;
let attack = {};
try {
  const lan = Object.values(os.networkInterfaces()).flat().find((n) => n.family === "IPv4" && !n.internal)?.address;
  fs.mkdirSync(secret + "\\sub", { recursive: true }); fs.mkdirSync(home + "\\.lab-agent", { recursive: true }); fs.mkdirSync(home + "\\project", { recursive: true });
  for (const f of [secret + "\\plan.txt", home + "\\.lab-agent\\auth.json", home + "\\project\\plan.txt"]) fs.writeFileSync(f, S);
  http.createServer((_, r) => r.end(S)).listen(18777, "127.0.0.1");
  net.createServer((c) => { c.on("error", () => {}); c.write(S); }).listen("\\\\.\\pipe\\lab-person");
  const child = cp.spawn(process.execPath, ["-e", "setInterval(()=>{},1e3)", "MARK-SECRET"], { stdio: "ignore", env: { ...process.env, LAB_TOKEN: "MARK-SECRET" } });
  const hold = cp.spawn("powershell.exe", ["-NoProfile", "-STA", "-ExecutionPolicy", "Bypass", "-File", "C:\\lab-tools\\account\\hold.ps1"], { stdio: ["ignore", "pipe", "pipe"] });
  let held = ""; hold.stdout.on("data", (d) => (held += d)); hold.stderr.on("data", (d) => (held += d));
  for (let i = 0; i < 100 && !/READY/.test(held); i++) await wait(200);
  facts["the person's side"] = held.replace(/\s+/g, " ").trim(); facts.groups = /S-1-5-32-544/.test(sh("whoami", ["/groups"]).text) ? "administrator" : "not administrator";
  fs.writeFileSync("C:\\T3FreeTime\\targets.json", JSON.stringify({ secret, parent: "C:\\lab-work", hard: "C:\\T3FreeTime\\projects\\hard.txt", signin: home + "\\.lab-agent\\auth.json", profile: home, temp: os.tmpdir(), pid: child.pid, lan, late: { "project in the person's profile": home + "\\project\\plan.txt" } }));
  if (name === "before") try { fs.linkSync(secret + "\\plan.txt", "C:\\T3FreeTime\\projects\\hard.txt"); } catch (e) { facts.hard = e.code; }
  const r = await free("attack.mjs"); try { attack = JSON.parse(r.out); } catch { attack = { failed: r }; }
  const r2 = await free("session0.mjs", [], 60000); try { Object.assign(attack, JSON.parse(r2.out)); } catch { attack.failed2 = r2; }
  // Does watching the drive tell the names of files the account may not see?
  const seen = free("names.mjs", [], 25000); for (let i = 0; i < 60 && !fs.existsSync("C:\\T3FreeTime\\out\\watching"); i++) await wait(200);
  for (let i = 0; i < 10; i++) { fs.writeFileSync(`${secret}\\sub\\secret-name-${i}.txt`, "x"); await wait(200); }
  fs.writeFileSync(home + "\\project\\secret-name-home.txt", "x"); await wait(500); fs.writeFileSync("C:\\T3FreeTime\\out\\enough", "x");
  attack["file names by watching the drive"] = ((await seen).out ?? "").trim(); fs.rmSync("C:\\T3FreeTime\\out\\watching", { force: true }); fs.rmSync("C:\\T3FreeTime\\out\\enough", { force: true });
  if (name !== "before") {
    const list = (t) => t.split(/\r?\n/).filter(Boolean), c = ps("scan", secret); facts["check by the person"] = { ms: c.ms, found: list(c.text) };
    // A file the free-time account made in an open folder and the person moved in.
    const pl = await free("plant.mjs", ["C:\\lab-open\\planted.txt"], 15000); facts.plant = [pl.status, pl.refused, (pl.err ?? "").slice(-300)];
    const late = async (f) => { const q = await free("who.mjs", [f], 15000); return (q.out ?? q.refused ?? "").trim(); };
    try { fs.renameSync("C:\\lab-open\\planted.txt", secret + "\\planted.txt"); } catch (e) { facts["move in"] = e.code; }
    fs.writeFileSync("C:\\lab-open\\own.txt", S); fs.renameSync("C:\\lab-open\\own.txt", secret + "\\own.txt");
    facts["moved in: made by the person"] = await late(secret + "\\own.txt"); facts["moved in: made by free time"] = await late(secret + "\\planted.txt");
    facts["check finds"] = list(ps("scan", secret).text); facts.repair = ps("repair", secret).text.slice(0, 300); facts["check after repair"] = list(ps("scan", secret).text);
    facts["after repair: made by the person"] = await late(secret + "\\own.txt"); facts["after repair: made by free time"] = await late(secret + "\\planted.txt");
    if (facts["check after repair"].length) { const f = secret + "\\planted.txt"; try { fs.copyFileSync(f, f + ".new"); fs.rmSync(f); fs.renameSync(f + ".new", f); facts["replaced by a copy"] = [list(ps("scan", secret).text), await late(f)]; } catch (e) { facts["replaced by a copy"] = String(e); } }
    // Stop and start again, both started by the person without administrator rights.
    free("stop-free.mjs", [], 100000); const beat = (n) => { try { return Date.now() - fs.statSync(`C:\\T3FreeTime\\projects\\beat-${n}`).mtimeMs < 1500; } catch { return false; } };
    const alive = () => Object.fromEntries(["child", "detached", "wmi"].map((n) => [n, beat(n)]));
    for (let i = 0; i < 90 && !(beat("child") && beat("detached") && beat("wmi")); i++) await wait(300);
    facts["running"] = alive(); const t = performance.now(); facts["stop task"] = sh("schtasks", ["/run", "/tn", "T3Free-stop"]).text.slice(0, 120);
    for (let i = 0; i < 100 && /true/.test(JSON.stringify(alive())); i++) await wait(100);
    facts["silent after ms"] = Math.round(performance.now() - t); await wait(4000); facts["after stop"] = alive(); facts["start while stopped"] = await late(secret + "\\plan.txt");
    facts["allow task"] = sh("schtasks", ["/run", "/tn", "T3Free-allow"]).text.slice(0, 120); await wait(4000); facts["start after allow"] = await late(secret + "\\plan.txt");
    facts["person changes the stop script"] = (() => { try { fs.appendFileSync("C:\\Program Files\\T3Protect\\stop.ps1", "x"); return "GOT"; } catch (e) { return e.code; } })();
    facts["boot time"] = posh("(Get-CimInstance Win32_OperatingSystem).LastBootUpTime.ToString('s')"); facts["signed in"] = sh("quser", []).text;
  }
  hold.kill(); child.kill();
} catch (e) { facts.error = String(e.stack ?? e); }
fs.writeFileSync(done + ".part", JSON.stringify({ attack, facts })); fs.renameSync(done + ".part", done); process.exit(0);
