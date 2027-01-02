#!/bin/bash
# The second account on macOS, as an administrator-owned helper would do it. Runs as root.
# usage: account.sh <verb> [folder]   CUT=<n> kills the run before step n; the same verb again has to finish the job.
PATH=/usr/bin:/bin:/usr/sbin:/sbin; export PATH; umask 022
FREE=t3free FID=540 JOB=codes.t3.freetime CTL=codes.t3.protected
BASE="/Library/Application Support/T3Code/protected" REC="$BASE/record" PROG="$BASE/program"
RUN="$BASE/run" FHOME=/Users/$FREE
SPEC="read,write,execute,append,delete,readattr,writeattr,readextattr,writeextattr,readsecurity,writesecurity,chown"
n=0
step() { n=$((n+1)); if [ "${CUT:-0}" = "$n" ]; then echo "cut before step $n: $*"; kill -9 $$; fi; [ -z "$LIST" ] || echo "step $n: $*"; }
get() { cat "$REC/$1" 2>/dev/null; }
# A record entry is whole or absent: a cut never leaves half a value.
put() { printf '%s\n' "$2" > "$REC/.$1.new" && mv -f "$REC/.$1.new" "$REC/$1"; }
exists() { dscl . -read /Users/$FREE UniqueID >/dev/null 2>&1; }
person() { get person; }
phome() { dscl . -read "/Users/$(person)" NFSHomeDirectory | sed 's/^NFSHomeDirectory: //'; }

plist() { # label, program verb, extra keys
  cat > "/Library/LaunchDaemons/.$1.new" <<P
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict><key>Label</key><string>$1</string>
<key>ProgramArguments</key><array><string>$PROG/$2</string>${3:+<string>$3</string>}</array>
$4</dict></plist>
P
  chown root:wheel "/Library/LaunchDaemons/.$1.new"; chmod 644 "/Library/LaunchDaemons/.$1.new"
  mv -f "/Library/LaunchDaemons/.$1.new" "/Library/LaunchDaemons/$1.plist"
}
load() { launchctl enable "system/$1"; launchctl print "system/$1" >/dev/null 2>&1 || launchctl bootstrap system "/Library/LaunchDaemons/$1.plist"; }

install() { # person's short name
  step record folder
  mkdir -p "$REC" "$PROG" "$RUN"; chown -R root:wheel "${BASE%/*}"; chmod -R go-w "${BASE%/*}"
  put state installing; put person "$1"
  step group
  dscl . -create /Groups/$FREE; dscl . -create /Groups/$FREE PrimaryGroupID $FID; dscl . -create /Groups/$FREE RealName "T3 free time"
  step account name
  dscl . -create /Users/$FREE
  dscl . -create /Users/$FREE IsHidden 1
  step account numbers
  # Its own group, never staff: staff is how one ordinary Mac account reads another one's home folder.
  dscl . -create /Users/$FREE UniqueID $FID; dscl . -create /Users/$FREE PrimaryGroupID $FID
  dscl . -create /Users/$FREE RealName "T3 free time"
  step account home and shell
  # No password is ever set, so there is none to keep and none to sign in with.
  dscl . -create /Users/$FREE NFSHomeDirectory $FHOME; dscl . -create /Users/$FREE UserShell /bin/zsh
  step no sign-in of any kind
  # A key the agent leaves in its own .ssh would open the stopped account again; a system job starts all the same.
  pwpolicy -u $FREE -disableuser >/dev/null 2>&1
  step home folder
  [ -d $FHOME/Library ] || createhomedir -c -u $FREE >/dev/null 2>&1
  mkdir -p $FHOME/projects; chown $FREE:$FREE $FHOME/projects; chmod 700 $FHOME
  # The person sees and edits the free-time projects, now and later ones.
  chmod -N $FHOME $FHOME/projects
  chmod +a "user:$1 allow list,search,readattr,readextattr,readsecurity" $FHOME
  chmod +a "user:$1 allow list,search,add_file,add_subdirectory,delete_child,read,write,append,execute,delete,readattr,writeattr,readextattr,writeextattr,readsecurity,file_inherit,directory_inherit" $FHOME/projects
  step keychain
  # The job has a session of its own (Chrome needs it on macOS 15). Without a keychain, saving a sign-in would wait for a window.
  sudo -n -H -u $FREE /bin/bash -c 'cd; K=$HOME/Library/Keychains/login.keychain-db; mkdir -p "${K%/*}"; [ -f "$K" ] || security create-keychain -p "" "$K"; security unlock-keychain -p "" "$K"; security set-keychain-settings "$K"; security default-keychain -d user -s "$K"; security list-keychains -d user -s "$K"' >/dev/null 2>&1
  step no timed jobs
  for f in cron at; do [ -e /private/var/at/$f.deny ] || { put made-$f yes; touch /private/var/at/$f.deny; }; grep -qx $FREE /private/var/at/$f.deny || echo $FREE >> /private/var/at/$f.deny; done
  step programs
  cp "$0" "$PROG/.account.new"; chmod 755 "$PROG/.account.new"; mv -f "$PROG/.account.new" "$PROG/account.sh"
  [ -f "$PROG/free.sh" ] || { printf '#!/bin/bash\nexec /bin/sleep 100000\n' > "$PROG/.free.new"; chmod 755 "$PROG/.free.new"; mv -f "$PROG/.free.new" "$PROG/free.sh"; }
  step free-time job
  plist $JOB free.sh "" "<key>SessionCreate</key><true/><key>UserName</key><string>$FREE</string><key>GroupName</key><string>$FREE</string><key>InitGroups</key><true/><key>WorkingDirectory</key><string>$FHOME</string><key>EnvironmentVariables</key><dict><key>HOME</key><string>$FHOME</string></dict><key>StandardOutPath</key><string>$FHOME/free.log</string><key>StandardErrorPath</key><string>$FHOME/free.log</string><key>ProcessType</key><string>Interactive</string>"
  step control jobs
  local v id; id=$(id -u "$1")
  for v in start stop check repair; do
    plist $CTL.$v account.sh ctl-$v "<key>inetdCompatibility</key><dict><key>Wait</key><false/></dict><key>Sockets</key><dict><key>s</key><dict><key>SockPathName</key><string>$RUN/$v</string><key>SockPathOwner</key><integer>$id</integer><key>SockPathMode</key><integer>384</integer></dict></dict>"
    load $CTL.$v
  done
  step finish
  load $JOB
  put uuid "$(dscl . -read /Users/$FREE GeneratedUID | awk '{print $2}')"
  put state installed
}

ace() { echo "user:$FREE deny $SPEC,file_inherit,directory_inherit"; }
parents() { local p; p=$(dirname "$1"); while [ "$p" != / ]; do case "$p" in /Users|/Volumes|/opt|/private|/Volumes/*/) ;; *) echo "$p";; esac; p=$(dirname "$p"); done; }
# Files the person locked in Finder refuse a rights change, also to root: unlock, change, lock again.
each() { # chmod operation, entry, folder
  local locked; locked=$(mktemp)
  find -x "$3" -flags +uchg -print0 > "$locked"
  xargs -0 chflags nouchg < "$locked"
  find -x "$3" ! -type l -print0 | xargs -0 chmod $1 "$2"
  xargs -0 chflags uchg < "$locked"; rm -f "$locked"
}
missing() { # files without our entry, or where an entry that lets somebody in is read before ours
  find -x "$1" ! -type l -print0 | xargs -0 ls -ledq | awk -v f="user:$FREE " '
    /^[-dpsbc][-rwxsStT]{9}/ { if (seen && !ok) bad++; seen=1; ok=0; early=0; next }
    /^ [0-9]+: / { if (/ allow /) early=1; else if (!early && index($0,f) && / deny (read|list),/ && /,chown/ && !/limit_inherit/) ok=1 }
    END { if (seen && !ok) bad++; printf "%d\n", bad }'
}
# A snapshot keeps the rights of its day, and every account may mount one. So none from an open time may stay.
volume() { df "$1" | awk 'NR==2{ $1=$2=$3=$4=$5=$6=$7=$8=""; sub(/^ +/,""); print}'; }
copies() { diskutil apfs listSnapshots "$(volume "$1")" 2>/dev/null | sed -n 's/^.*Name: *//p'; }
leftover() { copies "$1" | grep -Fxf "$REC/old-copies" 2>/dev/null | grep -c .; }
protect() {
  local d; d=$(cd "$1" && pwd -P) || return 1
  refuse "$d" || return 1
  step remember the old rights
  if [ "$(get folder)" != "$d" ]; then
    put old-mode "$(stat -f %Lp "$d")"; put folder-id "$(ident "$d")"; put folder "$d"
  fi
  put state protecting
  step stop free time
  stop || return 1
  step files that belong to nobody or to free time
  # A drive attached without owners stores "nobody"; an owner can always change the rights of a file.
  find -x "$d" \( -user 99 -o -user $FREE \) -print0 2>/dev/null | xargs -0 chown -h "$(person)"
  step close the folder
  # One change closes the whole tree at once, whatever it holds.
  chmod 700 "$d"
  step close every file
  each -a "$(ace)" "$d" 2>/dev/null; each +a "$(ace)" "$d"
  step folders above
  local p; while read -r p; do chmod -a "user:$FREE deny add_file,add_subdirectory,delete_child,delete,writeattr,writesecurity,chown" "$p" 2>/dev/null
    chmod +a "user:$FREE deny add_file,add_subdirectory,delete_child,delete,writeattr,writesecurity,chown" "$p"; done < <(parents "$d")
  step home of the person
  chmod -a "user:$FREE deny list,search,readattr,readextattr,readsecurity" "$(phome)" 2>/dev/null
  chmod +a "user:$FREE deny list,search,readattr,readextattr,readsecurity" "$(phome)"
  step old copies on the same disk
  copies "$d" > "$REC/.old.new"; mv -f "$REC/.old.new" "$REC/old-copies"
  local c; while read -r c; do [ -z "$c" ] || diskutil apfs deleteSnapshot "$(volume "$d")" -name "$c" >/dev/null 2>&1; done < "$REC/old-copies"
  step check
  put state protected
  check || { put state broken; return 1; }
}
# macOS joins entries for one account into one line, in its own order.
closed() { ls -led "$1" | grep -E "user:$FREE (inherited )?deny " | grep -qw "$2"; }
ident() { echo "$(diskutil info -plist "$(df "$1" | awk 'NR==2{print $1}')" | plutil -extract VolumeUUID raw -):$(stat -f %i "$1")"; }
refuse() { # places that cannot hold rights, or that are too wide to close
  local m; m=$(df "$1" | awk 'NR==2{ $1=$2=$3=$4=$5=$6=$7=$8=""; sub(/^ +/,""); print}')
  case "$1" in /|/Users|/Users/Shared|/Volumes|/Applications|/private|/private/*|"$(phome)"|"$(phome)"/Library*) echo "refused: too wide or not a project folder"; return 1;; esac
  mount | grep -F " on $m (" | grep -q noowners && { echo "refused: the drive ignores ownership"; return 1; }
  mount | grep -F " on $m (" | grep -Eq '\((apfs|hfs)' || { echo "refused: the drive has no rights: $(mount | grep -F " on $m (" | sed 's/.*(//;s/,.*//')"; return 1; }
  return 0
}
check() {
  local bad="" d x; d=$(get folder)
  [ "$(stat -f '%Su %Lp' "$REC" 2>/dev/null)" = "root 755" ] || bad="$bad; record folder"
  [ "$(get state)" = protected ] || bad="$bad; setup not finished ($(get state))"
  exists || bad="$bad; account missing"
  [ "$(dscl . -read /Users/$FREE GeneratedUID 2>/dev/null | awk '{print $2}')" = "$(get uuid)" ] || bad="$bad; account was made again"
  [ "$(dscl . -read /Users/$FREE PrimaryGroupID 2>/dev/null | awk '{print $2}')" = $FID ] || bad="$bad; account group changed"
  pwpolicy -u $FREE -authentication-allowed 2>&1 | grep -qi "disabled" || bad="$bad; account can sign in"
  for x in admin staff wheel operator _developer; do dseditgroup -o checkmember -m $FREE $x >/dev/null 2>&1 && bad="$bad; account is in $x"; done
  [ -d "$d" ] && [ "$(ident "$d")" = "$(get folder-id)" ] || { echo "NOT PROTECTED: folder gone or another one$bad"; return 1; }
  refuse "$d" >/dev/null || bad="$bad; drive ignores rights"
  [ "$(stat -f '%Su %Lp' "$d")" = "$(person) 700" ] || bad="$bad; folder open ($(stat -f '%Su %Lp' "$d"))"
  x=$(missing "$d"); [ "$x" = 0 ] || bad="$bad; $x files without the entry"
  x=$(find -x "$d" -user $FREE 2>/dev/null | wc -l | tr -d ' '); [ "$x" = 0 ] || bad="$bad; $x files belong to free time"
  closed "$(phome)" search || bad="$bad; home open"
  while read -r p; do closed "$p" delete_child || bad="$bad; folder above open"; done < <(parents "$d")
  [ -f "$REC/old-copies" ] && { x=$(leftover "$d"); [ "$x" = 0 ] || bad="$bad; $x old copies of the disk"; } || bad="$bad; old copies not looked at"
  # The last word is a real try as the account itself.
  x=$(sudo -n -u $FREE /bin/ls "$d" 2>&1) && bad="$bad; free time can list it"
  x=$(find -x "$d" -type f -print -quit); [ -z "$x" ] || { sudo -n -u $FREE /bin/cat "$x" >/dev/null 2>&1 && bad="$bad; free time can read it"; }
  [ -z "$bad" ] && { echo "PROTECTED"; return 0; }
  echo "NOT PROTECTED${bad}"; return 1
}
repair() { [ -n "$(get folder)" ] || return 1
  local d; d=$(get folder); [ "$(ident "$d" 2>/dev/null)" = "$(get folder-id)" ] || { echo "folder gone or another one"; return 1; }
  protect "$d"; }
running() { ps -axo pid=,ruid=,uid= | awk -v u=$FID '$2==u||$3==u{print $1}'; }
stop() {
  local i left
  launchctl disable system/$JOB; launchctl bootout system/$JOB 2>/dev/null
  for i in $(seq 1 60); do
    exists && { launchctl bootout user/$FID 2>/dev/null; crontab -u $FREE -r 2>/dev/null; sudo -n -u $FREE /bin/kill -KILL -1; } 2>/dev/null
    left=$(running); [ -z "$left" ] && { sleep 0.3; left=$(running); }
    [ -z "$left" ] && { echo "stopped after round $i"; return 0; }
    kill -KILL $left 2>/dev/null; sleep 0.1
  done
  echo "STILL RUNNING: $left"; return 1
}
start() { check || return 1; load $JOB; launchctl kickstart system/$JOB; }
undo() {
  local d p; d=$(get folder); [ -n "$d" ] || return 0
  step stop; stop || return 1
  step say it is open; put state undoing
  step files; each -a "$(ace)" "$d" 2>/dev/null
  step folder; chmod "$(get old-mode)" "$d"
  step folders above and home
  while read -r p; do chmod -a "user:$FREE deny add_file,add_subdirectory,delete_child,delete,writeattr,writesecurity,chown" "$p" 2>/dev/null; done < <(parents "$d")
  chmod -a "user:$FREE deny list,search,readattr,readextattr,readsecurity" "$(phome)" 2>/dev/null
  step forget the folder; rm -f "$REC/old-copies" "$REC/folder" "$REC/folder-id" "$REC/old-mode"; put state installed
}
remove() {
  [ -d "$REC" ] || { echo "nothing to remove"; return 0; }
  # Entries name the account by its number, so the rights go first and the account after them.
  undo || return 1
  step jobs
  launchctl enable system/$JOB
  for v in start check repair; do launchctl bootout system/$CTL.$v 2>/dev/null; done
  rm -f /Library/LaunchDaemons/{$JOB,$CTL.{start,check,repair}}.plist /Library/LaunchDaemons/.codes.t3.*
  step timed jobs
  for f in cron at; do [ -f /private/var/at/$f.deny ] && { grep -vx $FREE /private/var/at/$f.deny > /private/var/at/.$f.new; cat /private/var/at/.$f.new > /private/var/at/$f.deny; [ "$(get made-$f)" = yes ] && [ ! -s /private/var/at/$f.deny ] && rm -f /private/var/at/$f.deny; rm -f /private/var/at/.$f.new; }; done
  step temp folder
  exists && { t=$(sudo -n -u $FREE getconf DARWIN_USER_TEMP_DIR); case "$t" in /var/folders/*/*/T/) rm -rf "/private${t%/T/}";; esac; }
  step home; rm -rf $FHOME
  step account; exists && dscl . -delete /Users/$FREE; dscl . -delete /Groups/$FREE 2>/dev/null
  step record and the last job
  rm -f /Library/LaunchDaemons/$CTL.stop.plist; rm -rf "$BASE"; rmdir "${BASE%/*}" 2>/dev/null
  launchctl bootout system/$CTL.stop 2>/dev/null; return 0
}
verb=$1; shift
case "$verb" in
  ctl-*) verb=${verb#ctl-}; $verb 2>&1;;
  install|protect|check|repair|stop|start|undo|remove) "$verb" "$@";;
  *) exit 64;;
esac
