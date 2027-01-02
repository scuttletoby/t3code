#!/bin/bash
# Ordinary work as the free-time account, inside its real unit. Installs its own tools in its own home, as an agent would.
set -u; cd "$HOME"; mkdir -p tools work; exec > "$HOME/work.log" 2>&1
case $(uname -m) in aarch64) A=arm64;; *) A=x64;; esac
go() { local name=$1 t0=$(date +%s%3N); shift; local out; out=$(timeout 200 bash -c "$*" 2>&1); local c=$?
  printf '| %s | %s | %s ms | %s |\n' "$name" "$([ $c = 0 ] && echo yes || echo "NO $c")" $(($(date +%s%3N)-t0)) "$(tail -c $([ $c = 0 ] && echo 90 || echo 700) <<<"$out" | tr '\n|' '  ' | sed -E 's/[A-Za-z0-9_-]{30,}/***/g')"; }
export PATH="$HOME/tools/node/bin:$HOME/tools/npm/bin:$HOME/.cargo/bin:$PATH" npm_config_prefix="$HOME/tools/npm" npm_config_update_notifier=false
go "who and where" 'id; ls -m / /home'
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
