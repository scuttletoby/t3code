#!/bin/bash
# Ordinary work as the free-time account, inside its real unit. Installs its own tools in its own home, as an agent would.
set -u; cd "$HOME"; mkdir -p tools work; exec > "$HOME/work.log" 2>&1
case $(uname -m) in aarch64) A=arm64;; *) A=x64;; esac
go() { local name=$1 t0=$(date +%s%3N); shift; local out; out=$(timeout 200 bash -c "$*" 2>&1); local c=$?
  printf '| %s | %s | %s ms | %s |\n' "$name" "$([ $c = 0 ] && echo yes || echo "NO $c")" $(($(date +%s%3N)-t0)) "$(tail -c $([ $c = 0 ] && echo 90 || echo 700) <<<"$out" | tr '\n|' '  ' | sed -E 's/[A-Za-z0-9_-]{30,}/***/g')"; }
export PATH="$HOME/tools/node/bin:$HOME/tools/npm/bin:$HOME/.cargo/bin:$PATH" npm_config_prefix="$HOME/tools/npm" npm_config_update_notifier=false
go "who and where" 'id; ls -m / /home /srv 2>&1'
go "own Node from nodejs.org" "curl -fsSL https://nodejs.org/dist/v24.13.0/node-v24.13.0-linux-$A.tar.xz | tar xJ -C tools && mv tools/node-v* tools/node && node --version"
cd work
go "git clone over https" 'git config --global user.name Free; git config --global user.email free@example.invalid; git clone -q --depth 1 https://github.com/octocat/Hello-World hw && ls hw'
go "git commit" 'cd hw && git commit -q --allow-empty -m test && git log --oneline | head -1'
go "git over ssh reaches the server" 'ssh -o BatchMode=yes -o StrictHostKeyChecking=accept-new -T git@github.com 2>&1 | grep -i "permission denied (publickey)"'
go "npm install" 'mkdir -p n && cd n && npm init -y >/dev/null && npm install --no-audit --no-fund is-odd left-pad'
go "pnpm with its shared store" 'mkdir -p p && cd p && npm init -y >/dev/null && npx -y pnpm@10 add is-even'
go "native module built with the compiler" 'command -v gcc && mkdir -p c && cd c && echo "int main(){return 0;}" > a.c && gcc a.c -o a && ./a && echo built'
go "python venv and pip" 'python3 -m venv v && v/bin/pip -q install idna && v/bin/python -c "import idna; print(idna.__version__)"'
go "local web server and client" "node -e \"const h=require('http');const s=h.createServer((q,r)=>r.end('hi')).listen(0,()=>h.get({port:s.address().port},r=>{console.log(r.statusCode);process.exit(r.statusCode==200?0:1)}))\""
go "own namespaces (a provider's own sandbox)" 'unshare -Ur true && echo allowed'
if [ -n "${LAB_AGENTS:-}" ]; then
  go "install Claude and Codex" 'npm install -g --no-audit --no-fund @openai/codex@0.180.0 @anthropic-ai/claude-code@2.1.358 && claude --version && codex --version'
  go "Claude and Codex in Full access, scripted model" 'node $HOME/agents.mjs'
  go "Claude asks for a sign-in without a window" 'CLAUDE_CONFIG_DIR=$HOME/c2 timeout 20 claude auth login </dev/null 2>&1 | grep -o "https://[a-z.]*/[a-z/]*oauth/authorize" | head -1 | grep .'
  go "Codex asks for a sign-in without a window" 'CODEX_HOME=$HOME/x2; mkdir -p $CODEX_HOME; export CODEX_HOME; timeout 20 codex login --device-auth </dev/null 2>&1 | grep -o "https://[a-z./]*device" | head -1 | grep .'
  go "sign-in files are its own" 'mkdir -p $HOME/.claude $HOME/.codex; echo "{\"claudeAiOauth\":{\"accessToken\":\"lab\",\"expiresAt\":4102444800000,\"scopes\":[\"user:inference\"]}}" > $HOME/.claude/.credentials.json; CODEX_HOME=$HOME/.codex; export CODEX_HOME; echo lab-key | codex login --with-api-key; stat -c "%a %U %n" $HOME/.claude/.credentials.json $HOME/.codex/auth.json'
  go "T3 from its release" 'V=0.1.18-nightly.20261222.6600.fork.131; mkdir -p $HOME/t3 && curl -fsSL https://github.com/scuttletoby/t3code/releases/download/v$V/t3-$V-linux-x64.tar.gz | tar xz -C $HOME/t3 && find $HOME/t3 -maxdepth 2 | head -8'
fi
echo END
