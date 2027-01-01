// What a test suite with a local web server does.
import * as http from "node:http";
const server = http.createServer((_, res) => res.end("hello")).listen(0, "127.0.0.1", () => {
  const { port } = server.address();
  const request = http.get({ host: "127.0.0.1", port, agent: new http.Agent() }, (res) => {
    res.on("data", (data) => console.log("local server answered", res.statusCode, String(data).slice(0, 80)));
    res.on("end", () => process.exit(0));
  });
  request.on("error", (error) => (console.log("local server not reachable", error.code), process.exit(1)));
  setTimeout(() => (console.log("local server timeout"), process.exit(1)), 15000);
});
