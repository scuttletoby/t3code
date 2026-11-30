#!/usr/bin/env node
// Checks the follow config (.github/fork-follow.json, on stdin) and prints key=value lines for the
// keys it names. A file it cannot use is refused whole (exit 1, reason on stderr), so a typo never
// follows another upstream, branch or channel. Run by fork-follow-config.sh; the file's form:
// {"version": 1, "upstream": "owner/name", "seriesBranch": "main", "channel": "nightly"}
"use strict";

const KEYS = ["version", "upstream", "seriesBranch", "channel"];
const CHANNELS = ["nightly", "stable"];
// GitHub's own forms: an owner of letters, digits and single inner hyphens (39 at most), a name of
// letters, digits, ".", "_" and "-" that is not "." or "..".
const OWNER = /^[A-Za-z0-9](?:[A-Za-z0-9]|-(?=[A-Za-z0-9])){0,38}$/;
const NAME = /^[A-Za-z0-9._-]{1,100}$/;

function upstreamProblem(value) {
  if (typeof value !== "string") return "must be a string, owner/name";
  const parts = value.split("/");
  if (parts.length !== 2) return "must be owner/name";
  const [owner, name] = parts;
  if (!OWNER.test(owner)) return "has an owner GitHub would not accept";
  if (!NAME.test(name) || name === "." || name === "..")
    return "has a name GitHub would not accept";
  // The URL adds ".git" itself; "o/n.git" would fetch o/n.git.git.
  if (/\.git$/i.test(name)) return 'must name the repository without ".git"';
  return null;
}

// One branch, written out: the push guard compares it with the Environment's branch rule, so no
// wildcard, nothing git check-ref-format --branch refuses (such as HEAD), and a short branch name,
// not a full ref (refs/heads/main) or a remote's branch (origin/main).
function branchProblem(value) {
  if (typeof value !== "string" || value === "") return "must be a branch name";
  if (!/^[A-Za-z0-9._/-]+$/.test(value))
    return "may hold only letters, digits, '.', '_', '-' and '/'";
  const bad =
    value.startsWith("-") ||
    value
      .split("/")
      .some((part) => part === "" || part.startsWith(".") || part.endsWith(".lock")) ||
    value.includes("..") ||
    value.endsWith(".");
  if (bad || value === "HEAD") return "is not a name git accepts for a branch";
  if (value.startsWith("refs/") || value.startsWith("origin/"))
    return "must be the branch's short name (main, not refs/heads/main or origin/main)";
  return null;
}

// The keys of the top-level object, in order and as written (escapes decoded), so a key given
// twice is seen: JSON.parse keeps the last one silently. Only called on text JSON.parse accepted.
function topLevelKeys(text) {
  const keys = [];
  let depth = 0;
  for (let i = 0; i < text.length; i += 1) {
    const char = text[i];
    if (char === "{" || char === "[") depth += 1;
    else if (char === "}" || char === "]") depth -= 1;
    else if (char === '"') {
      let end = i + 1;
      while (text[end] !== '"') end += text[end] === "\\" ? 2 : 1;
      let next = end + 1;
      while (/\s/.test(text[next] ?? "")) next += 1;
      if (depth === 1 && text[next] === ":") keys.push(JSON.parse(text.slice(i, end + 1)));
      i = end;
    }
  }
  return keys;
}

function check(text) {
  let config;
  try {
    config = JSON.parse(text);
  } catch (error) {
    return { problem: `is not valid JSON (${error.message})` };
  }
  if (config === null || typeof config !== "object" || Array.isArray(config)) {
    return { problem: "must be one JSON object" };
  }
  const twice = topLevelKeys(text).find((key, index, keys) => keys.indexOf(key) !== index);
  if (twice !== undefined) return { problem: `has a key given twice: ${JSON.stringify(twice)}` };
  const unknown = Object.keys(config).filter((key) => !KEYS.includes(key));
  if (unknown.length > 0) {
    return {
      problem: `has keys it does not know: ${unknown.join(", ")} (known: ${KEYS.join(", ")})`,
    };
  }
  if (config.version !== 1) return { problem: 'must say "version": 1' };
  const lines = [];
  if ("upstream" in config) {
    const problem = upstreamProblem(config.upstream);
    if (problem) return { problem: `"upstream" ${problem}` };
    lines.push(`upstream=${config.upstream}`);
  }
  if ("seriesBranch" in config) {
    const problem = branchProblem(config.seriesBranch);
    if (problem) return { problem: `"seriesBranch" ${problem}` };
    lines.push(`seriesBranch=${config.seriesBranch}`);
  }
  if ("channel" in config) {
    if (!CHANNELS.includes(config.channel)) {
      return { problem: `"channel" must be ${CHANNELS.join(" or ")}` };
    }
    lines.push(`channel=${config.channel}`);
  }
  return { lines };
}

module.exports = { check };

if (require.main === module) {
  let text = "";
  process.stdin.setEncoding("utf8");
  process.stdin.on("data", (chunk) => (text += chunk));
  process.stdin.on("end", () => {
    const result = check(text);
    if (result.problem) {
      process.stderr.write(`${result.problem}\n`);
      process.exitCode = 1;
      return;
    }
    for (const line of result.lines) process.stdout.write(`${line}\n`);
  });
}
