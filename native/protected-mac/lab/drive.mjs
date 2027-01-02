// The smallest network drive macOS attaches: WebDAV with one folder, "secret", and nothing in it.
import * as NodeHttp from "node:http";

const entry = (path) =>
  `<D:response><D:href>${path}</D:href><D:propstat><D:prop><D:resourcetype><D:collection/></D:resourcetype><D:getlastmodified>Fri, 01 Jan 2027 00:00:00 GMT</D:getlastmodified></D:prop><D:status>HTTP/1.1 200 OK</D:status></D:propstat></D:response>`;
NodeHttp.createServer((request, response) => {
  request.resume();
  const path = new URL(request.url, "http://x").pathname.replace(/\/?$/, "/");
  const known = path === "/" || path === "/secret/";
  response.setHeader("DAV", "1, 2");
  response.setHeader("Allow", "OPTIONS, GET, HEAD, PROPFIND");
  if (request.method === "OPTIONS") return response.writeHead(200).end();
  if (request.method !== "PROPFIND" || !known) return response.writeHead(known ? 405 : 404).end();
  const paths = path === "/" && request.headers.depth !== "0" ? ["/", "/secret/"] : [path];
  response.writeHead(207, { "Content-Type": "application/xml; charset=utf-8" });
  response.end(
    `<?xml version="1.0" encoding="utf-8"?><D:multistatus xmlns:D="DAV:">${paths.map(entry).join("")}</D:multistatus>`,
  );
}).listen(8399, "127.0.0.1");
