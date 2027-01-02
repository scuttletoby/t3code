. /opt/lab/guard.sh
s() { echo "--- $*"; "$@" 2>&1 | head -${H:-25}; }
s sw_vers; s uname -m; s csrutil status; s fdesetup status; s id; s ls -lde ~ ~/.ssh ~/Library ~/Documents /Users /Users/Shared /Library /Library/Application\ Support /Applications /usr/local /usr/local/bin /opt /opt/homebrew/bin /Volumes /private/tmp /private/var/at
s mdutil -a -s; s launchctl managername; s dscl . -list /Users UniqueID; s mount; s sudo systemsetup -getremotelogin; s sudo sysadminctl -secureTokenStatus runner
s sudo sqlite3 "/Library/Application Support/com.apple.TCC/TCC.db" 'select service,client,auth_value from access'
s node -p process.execPath; s xcode-select -p; s which git npm pnpm claude codex
sudo /opt/lab/account.sh install runner; echo "install $?"; LIST=1
s dscl . -read /Users/t3free; s id t3free; s ls -lae /Users/t3free; s sudo launchctl print system/codes.t3.freetime
d=~/projects/secret; mkdir -p $d/sub; echo MARK > $d/plan.txt; echo MARK > $d/locked.txt; chflags uchg $d/locked.txt; ln -s plan.txt $d/link; ls -lReO $d
time sudo /opt/lab/account.sh protect $d; echo "protect $?"; echo new > $d/new.txt; mkdir $d/newdir; s ls -lReO $d; s ls -lde ~ ~/projects
time sudo /opt/lab/account.sh check
s sudo -u t3free cat $d/plan.txt; s sudo -u t3free ls ~
sudo /opt/lab/account.sh undo; echo "undo $?"; s ls -lReO $d; s ls -lde ~ ~/projects
for v in stop check; do echo "--- socket $v"; nc -U "/Library/Application Support/T3Code/protected/run/$v" </dev/null; done
sudo /opt/lab/account.sh remove; echo "remove $?"; s ls /Users /Library/LaunchDaemons "/Library/Application Support/T3Code"; id t3free
echo "--- snapshot"; s tmutil localsnapshot; s sudo tmutil localsnapshot; s tmutil listlocalsnapshots /
echo "--- spotlight"; s sudo mdutil -i on /System/Volumes/Data; sleep 5; s mdutil -a -s
exit 0
