# These scripts make accounts and change rights. They run on a disposable hosted runner and nowhere else.
[ "${GITHUB_ACTIONS:-}" = true ] && [ "${RUNNER_ENVIRONMENT:-}" = github-hosted ] && [ "$(uname)" = Darwin ] || { echo "hosted macOS runners only" >&2; exit 64; }
