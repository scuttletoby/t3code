// As the person: T3's own side of a pipe, made of T3's own parts. "key" makes the app's key and prints the pipe's name.
import * as NodeNet from "node:net";
import * as NodeFS from "node:fs";
import * as NodePath from "node:path";
import * as NodeURL from "node:url";
const [, , repo, mode, stateDir, name, givenKey] = process.argv;
const shared = await import(
  NodeURL.pathToFileURL(repo + "\\packages\\shared\\src\\desktopAppControl.ts").href
);
const key =
  givenKey ??
  (await shared.appPipeKey({
    stateDir,
    userId: undefined,
    onReclaimError: (e) => console.error(e),
  }));
if (mode === "key") {
  const target = shared.resolveDesktopAppControlAddress({
    stateDir,
    platform: "win32",
    tempDir: "",
    userId: undefined,
    joinPath: NodePath.join,
  });
  console.log(target.address);
  process.exit(key ? 0 : 1);
}
const server = NodeNet.createServer((socket) => {
  shared.answerPipeProof(socket, key);
  socket.on("error", () => {});
  socket.on("data", (line) =>
    NodeFS.appendFileSync("C:\\lab-labperson\\out\\real-got.txt", String(line)),
  );
});
const listen = () => server.listen(name);
server.on("error", (e) => {
  NodeFS.appendFileSync("C:\\lab-labperson\\out\\real-listen.txt", e.code + "\n");
  setTimeout(listen, 50);
});
server.on("listening", () =>
  NodeFS.writeFileSync("C:\\T3FreeTime\\out\\t3-up", String(Date.now())),
);
listen();
setTimeout(() => process.exit(0), 45_000);
