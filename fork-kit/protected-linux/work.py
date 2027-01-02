"""What a free-time agent needs, in the real unit: git, npm, pnpm, a compiler, its own web server, and a browser with its own sandbox."""
import re, sys
import lab
from lab import ACCOUNT, FREE, expect, good, in_unit, put, say, setup, why
lab.person(); print("| what | as wanted | answer |\n| --- | --- | --- |"); r = setup(); expect("setup", good(r), why(r))
put(FREE + "/free-work.sh", open(lab.HERE + "/free-work.sh").read(), who=ACCOUNT)
r = in_unit("bash $HOME/free-work.sh", 500); log = open(FREE + "/work.log").read(); print("| work | works | time | answer |\n| --- | --- | --- | --- |\n" + log, flush=True)
# A system without a compiler, venv or open namespaces is the system's own choice, the same for every account there.
bad = [l.split("|")[1].strip() for l in log.split("\n") if re.search(r"\| NO \d", l)]; expect("ordinary work", r["ok"] and not [b for b in bad if not re.search("compiler|venv|namespaces", b)], [bad, r])
if "browser" in sys.argv:
    r = in_unit("""export PATH=$HOME/tools/node/bin:$PATH; cd $HOME/work; npx -y playwright@1.66.1 install chromium-headless-shell > $HOME/pw.log 2>&1
    b=$(find $HOME/.cache/ms-playwright -type f -name 'headless_shell' -o -type f -name 'chrome-headless-shell' | head -1); echo '<title>x</title><p>free-page</p>' > p.html
    timeout 40 $b --disable-gpu --dump-dom file://$HOME/work/p.html > $HOME/look.out 2> $HOME/look.err""", 300)
    expect("a browser with its own sandbox", "free-page" in open(FREE + "/look.out").read(), open(FREE + "/look.err").read()[-200:])
r = lab.program("check"); expect("check after the work", good(r), why(r)); r = lab.undo(); expect("undo", good(r), why(r)); lab.finish()
