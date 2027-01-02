/** Used by both the setup terminal and the server. Never pipe a partial download to a shell. */
export function codexInstallCommand(windows: boolean) {
  if (windows) {
    return "& { $ErrorActionPreference='Stop'; $previous=$env:CODEX_NON_INTERACTIVE; try { $script=irm https://chatgpt.com/codex/install.ps1; if ([string]::IsNullOrWhiteSpace($script)) { throw 'Empty Codex installer' }; $env:CODEX_NON_INTERACTIVE='1'; iex $script } finally { $env:CODEX_NON_INTERACTIVE=$previous } }";
  }
  return `(command -v curl >/dev/null || { echo 'Install curl to download Codex.' >&2; exit 127; }; script=$(curl -q -fsSL --proto '=https' https://chatgpt.com/codex/install.sh) && [ -n "$script" ] || exit 69; printf '%s\\n' "$script" | CODEX_NON_INTERACTIVE=1 sh)`;
}
