// Fork only (host tools, design docs/fork/host-tools.md §6.7 "Redaction everywhere"): token-shape redaction, one list
// for every output path that carries text read on the owner's computer (observe text, titles, diffs; later bridge
// results, `host_run` output and the logs).

/** Token shapes (design §4.3 rule 2): provider and forge keys, JWTs, bearer values, a URL's user part, private keys. */
const TOKEN_SHAPES: ReadonlyArray<RegExp> = [
  /\b(?:sk-|sk_live_|pk_live_|rk_live_|gh[pousr]_|github_pat_|glpat-|xox[abprs]-|xapp-|npm_|hf_|AIza|AKIA|ASIA)[A-Za-z0-9_-]{8,}/gu,
  /\beyJ[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+/gu,
  /\b(Bearer\s+)[A-Za-z0-9._~+/-]{16,}=*/giu,
  /\b([a-z][a-z0-9+.-]*:\/\/)[^\s/@]+@/giu,
  // A block cut by the end of the text is redacted to the end.
  /-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----[\s\S]*?(?:-----END [A-Z0-9 ]*PRIVATE KEY-----|$)/gu,
];

/** The text with every token shape replaced by `[redacted]` (a bearer's or a URL's lead-in is kept). */
export function redactTokenShapes(text: string): string {
  let out = text;
  for (const shape of TOKEN_SHAPES) {
    out = out.replace(shape, (_match, keep?: string) =>
      typeof keep === "string" ? `${keep}[redacted]` : "[redacted]",
    );
  }
  return out;
}
