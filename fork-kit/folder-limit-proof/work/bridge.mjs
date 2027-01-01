// Runs INSIDE the limit, in front of the agent. The sandbox runtime does not pass standard input on
// (anthropics/sandbox-runtime#623), so the input comes over one loopback connection through the
// runtime's own proxy, opened with a key that works once. Output keeps using the normal streams.
import * as cp from "node:child_process";
import * as http from "node:http";

const { LAB_BRIDGE, ...env } = process.env;
const [port, key] = LAB_BRIDGE.split(":");
const proxy = new URL(env.http_proxy ?? env.HTTP_PROXY);
const request = http.request({
  host: proxy.hostname,
  port: proxy.port,
  method: "CONNECT",
  path: `127.0.0.1:${port}`,
  agent: false,
  headers: { "proxy-authorization": "Basic " + Buffer.from(decodeURIComponent(proxy.username) + ":" + decodeURIComponent(proxy.password)).toString("base64") },
});
const fail = (why) => (console.error("bridge: " + why), process.exit(97));
request.on("error", (error) => fail(error.message));
request.on("connect", (response, socket) => {
  if (response.statusCode !== 200) fail("refused " + response.statusCode);
  socket.write(key + "\n");
  const child = cp.spawn(process.argv[2], process.argv.slice(3), { env, stdio: ["pipe", "inherit", "inherit"], windowsHide: true });
  socket.pipe(child.stdin);
  child.stdin.on("error", () => {});
  socket.on("error", () => child.stdin.end());
  child.on("error", (error) => fail(error.message));
  child.on("exit", (code) => process.exit(code ?? 98));
});
request.end();
