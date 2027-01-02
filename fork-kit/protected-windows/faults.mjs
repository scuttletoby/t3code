// Something changes behind T3's back. Each time the check must say so, and setup or repair must put it right.
import * as NodeFS from "node:fs";
import * as L from "./lib.mjs";
const { expect } = L;
const [, , part] = process.argv;
for (const d of [L.WORK, L.OPEN + "\\shared"]) NodeFS.mkdirSync(d, { recursive: true });
const person = L.makeAccount("labperson");
L.posh(`icacls ${L.WORK} /grant 'labperson:(OI)(CI)F' /Q`);
L.makeProject();
await L.asPerson("run.mjs", ["cmd.exe", "/c", "ver"]);
const before = L.rights();
const wanted = L.wanted(person);
const set = () => {
  const r = L.program("setup", wanted);
  expect("  setup puts it right", r.done === true && r.check?.closed === true, r.done ? "" : r);
  return r.done;
};
if (!set()) L.finish();
const fault = async (title, change, key, mend = set) => {
  await change();
  const r = L.program("check");
  expect(title, r.closed === false && r.reason?.key === key, r);
  await mend();
};
const user = "t3-free-time";
if (part === "rights") {
  await fault(
    "password changed by somebody",
    () => L.posh(`net user ${user} 'Other-Pass-77!x' | Out-Null`),
    "setup-not-finished",
  );
  await fault("account deleted", () => L.posh(`Remove-LocalUser ${user}`), "setup-not-finished");
  expect(
    "  the record keeps the old account's number",
    JSON.parse(NodeFS.readFileSync(L.RECORD, "utf8")).protectedProjects.accounts.earlierFreeTime
      ?.length === 1,
  );
  await fault(
    "account made an administrator",
    () => L.posh(`Add-LocalGroupMember -SID S-1-5-32-544 -Member ${user}`),
    "too-many-rights",
  );
  await fault(
    "account put in another group",
    () =>
      L.posh(`New-LocalGroup labgroup | Out-Null; Add-LocalGroupMember labgroup -Member ${user}`),
    "too-many-rights",
  );
  await fault(
    "every account put in Backup Operators",
    () => L.posh("net localgroup 'Backup Operators' 'Authenticated Users' /add | Out-Null"),
    "too-many-rights",
    () => L.posh("net localgroup 'Backup Operators' 'Authenticated Users' /delete | Out-Null"),
  );
  const repair = async () => {
    const r = await L.personProgram("repair");
    expect("  repair by the person puts it right", r.closed === true, r.closed ? "" : r);
  };
  await fault(
    "somebody reset the folder's rights",
    () => L.sh("icacls", [L.SECRET, "/reset", "/T", "/Q", "/C"]),
    "file-open",
    repair,
  );
  await fault(
    "one file opened for everyone",
    () => L.sh("icacls", [L.SECRET + "\\sub\\deep\\more.txt", "/grant", "*S-1-1-0:R"]),
    "file-open",
    repair,
  );
  await fault(
    "a file without any list of rights",
    () =>
      L.posh(
        `$a=New-Object Security.AccessControl.FileSecurity; $a.SetSecurityDescriptorSddlForm('D:NO_ACCESS_CONTROL'); [IO.File]::SetAccessControl('${L.SECRET}\\plan.txt',$a)`,
      ),
    "file-open",
    repair,
  );
  await fault(
    "the person's own folder opened",
    () => L.posh("icacls C:\\Users\\labperson /grant '*S-1-5-32-545:(RX)' /Q"),
    "file-open",
    () => L.posh("icacls C:\\Users\\labperson /remove '*S-1-5-32-545' /Q"),
  );
  await fault(
    "a folder above may be listed again",
    () => L.sh("icacls", [L.WORK, "/remove:d", user]),
    "setup-not-finished",
  );
  await fault(
    "a task changed",
    () =>
      L.posh(
        "$t=Get-ScheduledTask -TaskPath '\\T3Code\\' -TaskName 'Free time stop'; $t.Settings.Enabled=$false; $t | Set-ScheduledTask | Out-Null",
      ),
    "setup-not-finished",
  );
  await fault(
    "a task removed",
    () =>
      L.posh(
        "Unregister-ScheduledTask -TaskPath '\\T3Code\\' -TaskName 'Free time stop' -Confirm:$false",
      ),
    "setup-not-finished",
  );

  L.posh("Remove-LocalGroup labgroup");
} else {
  // Links out of the project: nobody answered, so not protected.
  NodeFS.symlinkSync(L.OPEN + "\\shared", L.SECRET + "\\shared", "junction");
  const linked = L.program("check");
  expect(
    "a new link out of the project",
    linked.closed === false && linked.reason?.key === "file-open",
    linked,
  );
  const asks = L.program("setup", wanted);
  expect("setup asks about it", asks.done === false && asks.questions?.links?.length === 1, asks);
  const leave = L.program("setup", L.wanted(person, { leftOpen: [L.OPEN + "\\shared"] }));
  expect("answered: leave it", leave.done === true, leave.done ? "" : leave);
  const both = L.program("setup", L.wanted(person, { linkedFolders: [L.OPEN + "\\shared"] }));
  expect("answered: close it too", both.done === true, both.done ? "" : both);
  NodeFS.writeFileSync(L.OPEN + "\\shared\\x.txt", L.MARK);
  await L.freeIsOut("the linked folder is closed", L.OPEN + "\\shared\\x.txt");
  const fewer = L.program("setup", wanted);
  expect(
    "a closed folder is not dropped by a shorter list",
    fewer.done !== true && /Undo first/.test(fewer.notPossible ?? ""),
    fewer,
  );
  const all = L.wanted(person, { linkedFolders: [L.OPEN + "\\shared"] });
  const setAll = () => {
    const r = L.program("setup", all);
    expect("  setup puts it right", r.done === true && r.check?.closed === true, r.done ? "" : r);
  };

  // The folder itself. An open folder in its place is the trap.
  NodeFS.renameSync(L.SECRET, L.WORK + "\\moved");
  await fault(
    "the folder is gone",
    () => {},
    "folder-missing",
    () => {},
  );
  NodeFS.mkdirSync(L.SECRET);
  await fault(
    "another folder in its place",
    () => {},
    "folder-changed",
    () => {},
  );
  await L.freeIsOut("the moved folder stays closed", L.WORK + "\\moved\\plan.txt");
  NodeFS.rmdirSync(L.SECRET);
  NodeFS.renameSync(L.WORK + "\\moved", L.SECRET);
  expect("moved back: closed", L.program("check").closed === true);

  // Record and state: empty, damaged, of somebody else.
  const text = NodeFS.readFileSync(L.RECORD, "utf8");
  await fault(
    "record empty",
    () => NodeFS.writeFileSync(L.RECORD, ""),
    "record-unreadable",
    setAll,
  );
  await fault(
    "record damaged",
    () => NodeFS.writeFileSync(L.RECORD, text.slice(0, 90)),
    "record-unreadable",
    setAll,
  );
  await fault("record gone", () => NodeFS.rmSync(L.RECORD), "setup-not-finished", setAll);
  await fault(
    "state damaged",
    () => NodeFS.writeFileSync(L.OWN + "\\state.json", "{"),
    "record-unreadable",
    setAll,
  );
  await fault(
    "state gone",
    () => NodeFS.rmSync(L.OWN + "\\state.json"),
    "setup-not-finished",
    setAll,
  );
  const foreign = JSON.stringify({ version: 1, organization: "Example Ltd", limits: {} });
  await fault(
    "a company's policy in the record's place",
    () => NodeFS.writeFileSync(L.RECORD, foreign),
    "company-policy",
    () => {
      const r = L.program("setup", all);
      expect(
        "  setup leaves a company's policy alone",
        r.reason?.key === "company-policy" && NodeFS.readFileSync(L.RECORD, "utf8") === foreign,
        r,
      );
      const u = L.program("undo");
      expect(
        "  and so does undo",
        u.reason?.key === "company-policy" && NodeFS.readFileSync(L.RECORD, "utf8") === foreign,
        u,
      );
      NodeFS.writeFileSync(L.RECORD, text);
    },
  );
  setAll();

  NodeFS.rmdirSync(L.SECRET + "\\shared");
}
const undone = L.program("undo");
expect("undo", undone.undone === true && undone.left.length === 0, undone);
L.sameRights("every owner and right as before", before, L.rights());
L.say("goes at the next start", undone?.atNextStart ?? "");
expect("nothing of setup is left", L.leftovers() === "", L.leftovers());
L.finish();
