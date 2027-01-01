import { strict as assert } from "node:assert";
import { spawn, spawnSync } from "node:child_process";
import { randomUUID } from "node:crypto";
import * as fs from "node:fs";
import * as path from "node:path";
import { DatabaseSync } from "node:sqlite";
import * as NodeServices from "@effect/platform-node/NodeServices";
import * as NodeCrypto from "@effect/platform-node/NodeCrypto";
import { CodexSettings } from "@t3tools/contracts";
import { withVendorCliInstallPath } from "@t3tools/provider-core/server/instanceEnvironment";
import { vendorCliInstallCommand } from "@t3tools/shared/vendorCliInstall";
import * as HostProcess from "@t3tools/shared/HostProcess";
import * as Effect from "effect/Effect";
import * as Schema from "effect/Schema";
import * as Layer from "effect/Layer";
import * as Stream from "effect/Stream";
import * as Option from "effect/Option";
import { hostChecks } from "./src/cli/forkWindowsHost.ts";
import * as Vendor from "./src/provider/VendorCliInstallation.ts";
import { checkCodexProviderStatus } from "./src/provider/CodexProvider.ts";

assert.equal(process.platform, "win32");
assert.equal(process.env.RUNNER_ENVIRONMENT, "github-hosted");
const home = fs.mkdtempSync(path.join(process.env.RUNNER_TEMP,"codex-proof-"));
const sys = path.join(process.env.SystemRoot,"System32");
const bin = path.join(sys,"WindowsPowerShell","v1.0");
const safePath = [bin,sys,process.env.SystemRoot].join(";");
const cli = process.argv[3];
const bash = path.join(process.env.ProgramFiles,"Git","bin","bash.exe");
// A real server passes its whole environment on; the profile folders point at a disposable home,
// and TEMP is a sibling: Codex warns on stderr when its home is inside TEMP.
const tmp = fs.mkdtempSync(path.join(process.env.RUNNER_TEMP,"codex-proof-tmp-"));
const env = Object.fromEntries(Object.entries(process.env).filter(([k])=>!/^(path|github_.*|actions_.*|.*token.*)$/i.test(k)));
Object.assign(env,{HOME:home,USERPROFILE:home,LOCALAPPDATA:home+"\\AppData\\Local",APPDATA:home+"\\AppData\\Roaming",
  TEMP:tmp,TMP:tmp,CODEX_HOME:home+"\\.codex",CODEX_RELEASE:"0.180.0",PATH:safePath});
for(const dir of [env.LOCALAPPDATA,env.APPDATA,env.CODEX_HOME])fs.mkdirSync(dir,{recursive:true});
const releases=path.join(env.CODEX_HOME,"packages","standalone","releases");
process.chdir(["index","recover"].includes(process.argv[2])?env.CODEX_HOME:home);
process.env.PATH=safePath;
Object.assign(process.env,env);
const main=Effect.gen(function* () {
  if (process.argv[2]==="tools") {
    const result = yield* hostChecks(()=>Effect.void).check().pipe(Effect.flip);
    assert.match(result.userMessage,/Install Git for Windows/);
    console.log("PASS missing Git produced Windows setup guidance");
    const sh=spawnSync(bash,["--noprofile","--norc","-c","PATH=/not-installed; "+vendorCliInstallCommand("codex","linux")],{encoding:"utf8"});
    assert.equal(sh.status,127);
    assert.match(sh.stderr,/Install curl/);
    console.log("PASS missing curl stopped the POSIX installer with exit 127");
  } else if (process.argv[2]==="install") {
    const paths=yield* withVendorCliInstallPath(env);
    const install=Effect.fn(function* (service) {
      const job=yield* service.start({driver:"codex",env:paths});
      return yield* service.changes("codex").pipe(
        Stream.filter(s=>s.operationId===job.operationId && ["succeeded","failed","cancelled"].includes(s.phase)),
        Stream.runHead,Effect.map(Option.getOrThrow));
    });
    let requests=0;
    const offline = yield* Vendor.make({scriptCommand:()=>{
      requests++;
      return {command:"powershell.exe",args:["-NoProfile","-NonInteractive","-Command",
        "[Net.WebRequest]::DefaultWebProxy = New-Object Net.WebProxy('http://127.0.0.1:1'); "+vendorCliInstallCommand("codex","windows")]};
    }});
    const failed=yield* install(offline);
    assert.equal(failed.phase,"failed");
    assert.equal(requests,1);
    assert.ok(!fs.existsSync(releases),"offline run must not reach the vendor installer");
    console.log("PASS unavailable network reported",failed.message);
    const actual=yield* Vendor.make();
    const begun=yield* actual.start({driver:"codex",env:paths});
    const staged=()=>fs.existsSync(releases)&&fs.readdirSync(releases).some(n=>n.startsWith(".staging"));
    const limit=Date.now()+120000;
    while(!staged()&&Date.now()<limit)yield* Effect.sleep("20 millis");
    assert.ok(staged(),"install never reached unpacking");
    const stopped=yield* actual.cancel("codex",begun.operationId);
    assert.equal(stopped.phase,"cancelled",stopped.message);
    console.log("PASS cancelled while unpacking, left",fs.readdirSync(releases).join(","));
    const first=yield* install(actual);
    assert.equal(first.phase,"succeeded",first.message);
    assert.equal(first.installedVersion,"0.180.0");
    assert.ok(first.executablePath.toLowerCase().startsWith(home.toLowerCase()+path.sep));
    console.log("PASS vendor PowerShell installer returned a runnable CLI",first.installedVersion);
    const again=yield* install(offline);
    assert.equal(again.phase,"succeeded");
    assert.equal(again.installedVersion,first.installedVersion);
    assert.ok(again.executablePath===first.executablePath);
    assert.equal(requests,1);
    console.log("PASS offline reuse without running installer");
    for(const [label,temp] of [["inside",home],["outside",tmp]]){
      const v=spawnSync(first.executablePath,["--version"],{encoding:"utf8",env:{...env,TEMP:temp,TMP:temp}});
      console.log("CONTROL Codex home",label,"TEMP: exit",v.status,"stderr:",v.stderr.trim()||"(empty)");
    }
  } else {
    fs.writeFileSync("config.toml",'model_provider = "fixture"\n[model_providers.fixture]\nname = "Fixture"\nbase_url = "http://127.0.0.1:1/v1"\nwire_api = "responses"\nrequires_openai_auth = false\n');
    const folder="sessions/2026/12/01";
    fs.mkdirSync(folder,{recursive:true});
    const count=14000;
    const timestamp="2026-12-01T12:00:00.000Z";
    for(let i=0;i<count;i++){
      const id=randomUUID();
      const session={timestamp,type:"session_meta",payload:{id,timestamp,cwd:home,originator:"codex_cli_rs",cli_version:"0.180.0",source:"cli",model_provider:"openai"}};
      const question={timestamp,type:"event_msg",payload:{type:"user_message",message:"test"}};
      fs.writeFileSync(path.join(folder,"rollout-2026-12-01T12-00-00-"+id+".jsonl"),JSON.stringify(session)+"\n"+JSON.stringify(question)+"\n");
    }
    const read=()=>{
      const file=fs.readdirSync(env.CODEX_HOME).find(s=>/^state_\d+\.sqlite$/.test(s));
      if(!file)return {rows:0,status:"none"};
      const db=new DatabaseSync(file,{readOnly:true,timeout:5000});
      try {
        return {rows:db.prepare("select count(*) as n from threads").get().n,status:db.prepare("select status from backfill_state").get()?.status};
      } catch(e) { if(/no such table/.test(e.message))return {rows:0,status:"none"}; throw e; }
      finally { db.close(); }
    };
    if(process.argv[2]==="recover"){
      // Kill a real writer part-way, then let T3 wait out Codex's own 15-minute lease. No clock or database edits.
      const writer=spawn(cli,["app-server"],{env,stdio:["pipe","ignore","ignore"]});
      writer.stdin.write(JSON.stringify({id:1,method:"initialize",params:{clientInfo:{name:"proof",version:"0.0.1"}}})+"\n");
      const limit=Date.now()+90000;
      let at=read();
      while(at.rows<3000&&at.status!=="complete"&&Date.now()<limit){yield* Effect.sleep("100 millis");at=read();}
      const gone=new Promise(done=>writer.once("exit",done));
      writer.kill();
      yield* Effect.promise(()=>gone);
      at=read();
      console.log("interrupted at rows",at.rows,"index status",at.status);
      assert.ok(at.rows>0&&at.rows<count);
      assert.equal(at.status,"running");
    }
    const settings=Schema.decodeSync(CodexSettings)({enabled:true,binaryPath:cli,homePath:env.CODEX_HOME});
    for(const mode of ["cold","warm"]){
      const start=Date.now();
      const result=yield* checkCodexProviderStatus(settings,undefined,env);
      const ms=Date.now()-start;
      console.log(mode,"status",result.status,"version",result.version,"elapsed ms",ms);
      assert.equal(result.status,"ready");
      assert.equal(result.version,"0.180.0");
      const db=new DatabaseSync(fs.readdirSync(env.CODEX_HOME).find(s=>/^state_\d+\.sqlite$/.test(s)),{readOnly:true});
      const rows=db.prepare("select count(*) as n from threads").get().n;
      const status=db.prepare("select status from backfill_state").get().status;
      db.close();
      console.log(mode,"rows",rows,"index status",status);
      assert.equal(rows,count);
      assert.equal(status,"complete");
      if(mode==="warm")assert.ok(ms<20000);
    }
  }
});
await Effect.runPromise(main.pipe(Effect.scoped,Effect.provideService(HostProcess.HomeDirectory,home),Effect.provide(Layer.mergeAll(NodeServices.layer, NodeCrypto.layer))));
