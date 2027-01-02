import * as fs from "node:fs"; try { fs.readFileSync(process.argv[2]); console.log("READ as", process.env.USERNAME); } catch (e) { console.log("no:", e.code, "as", process.env.USERNAME); }
