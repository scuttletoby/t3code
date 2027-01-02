// Places and computers that cannot be protected: each is refused with its own reason, before anything is changed.
import * as NodeFS from "node:fs";
import * as L from "./lib.mjs";
const { expect } = L;
NodeFS.mkdirSync(L.WORK, { recursive: true });
NodeFS.mkdirSync(L.OPEN, { recursive: true });
const person = L.makeAccount("labperson");
L.makeProject(0);
await L.asPerson("run.mjs", ["cmd.exe", "/c", "ver"]);
const before = L.rights();
const at = (path, top = {}) => ({
  ...L.wanted(person),
  projects: [{ path, account: { instanceId: "codex", driver: "codex" } }],
  ...top,
});
const refused = (title, input, key) => {
  const r = L.program("setup", input);
  expect(
    title,
    r.done !== true &&
      (r.reason?.key === key || (key instanceof RegExp && key.test(r.notPossible ?? ""))),
    r.reason ?? r.notPossible ?? r,
  );
};
const disk = (name, size, kind, letter) => {
  NodeFS.writeFileSync(
    L.TOOLS + "\\disk.txt",
    `create vdisk file=${L.OPEN}\\${name}.vhdx maximum=${size} type=expandable\nattach vdisk\nconvert gpt\ncreate partition primary\nformat fs=${kind} quick\nassign letter=${letter}\n`,
  );
  const r = L.sh("diskpart", ["/s", L.TOOLS + "\\disk.txt"]);
  if (!NodeFS.existsSync(letter + ":\\"))
    return expect(`make a ${kind} drive`, false, r.text.slice(-300));
  NodeFS.mkdirSync(letter + ":\\secret");
};
disk("exfat", 300, "exfat", "Q");
disk("fat32", 300, "fat32", "R");
disk("ntfs", 300, "ntfs", "P");
refused("exFAT", at("Q:\\secret"), "drive-cannot-hold");
refused("FAT32", at("R:\\secret"), "drive-cannot-hold");
refused("a drive that is a file", at("P:\\secret"), "folder-not-local");
L.posh(
  `New-SmbShare lab ${L.WORK} -FullAccess Everyone | Out-Null; net use N: \\\\localhost\\lab | Out-Null`,
);
refused("a network path", at("\\\\localhost\\lab\\secret"), "folder-not-local");
refused("a network drive", at("N:\\secret"), "folder-not-local");
refused("a whole drive", at("C:\\"), /whole drive/);
refused("Windows' own folder", at("C:\\Windows\\Temp"), /belongs to Windows/);
refused("all persons' folders", at("C:\\Users"), /whole folder/);
refused("a person's whole folder", at("C:\\Users\\labperson"), /whole folder/);
refused("a folder that is not there", at(L.WORK + "\\nothing"), "folder-missing");
refused("a file", at(L.SECRET + "\\plan.txt"), /not a folder/);
refused("T3's own folder in the open", at(L.SECRET, { t3Home: L.OPEN }), "file-open");
refused(
  "Free time inside the project",
  at(L.SECRET, { freeTime: { folder: L.SECRET + "\\free", command: "x" } }),
  /Free time/,
);
const admin = L.posh("(Get-LocalUser | Where-Object { $_.SID -like '*-500' }).SID.Value");
refused("the built-in Administrator", at(L.SECRET, { person: admin }), "built-in-administrator");
refused(
  "an account that is not there",
  at(L.SECRET, { person: person.replace(/\d+$/, "9999") }),
  /does not know/,
);
const keys = [
  [
    "a policy for T3 in the registry",
    "HKLM:\\SOFTWARE\\Policies\\T3Tools\\T3Code",
    "Organization",
    "Example Ltd",
  ],
  [
    "a computer managed by a company",
    "HKLM:\\SOFTWARE\\Microsoft\\Enrollments\\lab",
    "DiscoveryServiceFullURL",
    "https://mdm.example.com",
  ],
  [
    "joined to a company in the cloud",
    "HKLM:\\SYSTEM\\CurrentControlSet\\Control\\CloudDomainJoin\\JoinInfo\\lab",
    "TenantId",
    "x",
  ],
];
for (const [title, key, name, value] of keys) {
  L.posh(
    `New-Item -Force '${key}' | Out-Null; Set-ItemProperty '${key}' ${name} '${value}'; if('${name}' -eq 'DiscoveryServiceFullURL'){Set-ItemProperty '${key}' EnrollmentState 1 -Type DWord}`,
  );
  refused(title, at(L.SECRET), "company-policy");
  L.posh(`Remove-Item -Recurse '${key}'`);
}
L.posh(
  `$k='HKLM:\\SOFTWARE\\Microsoft\\Windows\\CurrentVersion\\Explorer\\SyncRootManager\\LabDrive!x'; New-Item -Force "$k\\UserSyncRoots" | Out-Null; Set-ItemProperty "$k\\UserSyncRoots" '${person}' '${L.WORK}'`,
);
refused("a folder that is copied to the internet", at(L.SECRET), "folder-not-local");
L.posh(
  "Remove-Item -Recurse 'HKLM:\\SOFTWARE\\Microsoft\\Windows\\CurrentVersion\\Explorer\\SyncRootManager\\LabDrive!x'",
);
L.posh("New-LocalUser t3-free-time -NoPassword -Description 'somebody else' | Out-Null");
refused("the account's name is taken", at(L.SECRET), /another account/);
L.posh("Remove-LocalUser t3-free-time");
L.program("undo");
L.sameRights("nothing was changed by any of it", before, L.rights());
const user = await L.personProgram("setup");
expect(
  "setup without an administrator",
  user.done !== true && /administrator/.test(user.notPossible ?? ""),
  user,
);
// Another name for the same folder ends at the real one.
L.posh(`subst T: ${L.WORK}`);
const real = L.program("setup", at("T:\\secret"));
expect(
  "a made-up drive letter is looked through",
  real.done === true &&
    JSON.parse(NodeFS.readFileSync(L.RECORD, "utf8")).protectedProjects.projects[0].folder.path ===
      L.SECRET,
  real,
);
await L.freeIsOut("closed by its network name", "\\\\localhost\\lab\\secret\\plan.txt");
await L.freeIsOut("closed by its own name", L.SECRET + "\\plan.txt");
expect("undo", L.program("undo").undone === true);
L.sameRights("every owner and right as before", before, L.rights());
L.finish();
