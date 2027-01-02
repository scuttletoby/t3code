. /opt/lab/guard.sh
s() { echo "--- $*"; "$@" 2>&1 | head -${H:-25}; }
s sudo sqlite3 "/Library/Application Support/com.apple.TCC/TCC.db" "select client,auth_value from access where service='kTCCServiceSystemPolicyAllFiles'"
s bash -c 'launchctl print-disabled system | grep -i -E "backup|=> (disabled|true)"'; s bash -c "sudo launchctl print system/com.apple.backupd | head -30"; s bash -c "sudo launchctl print system/com.apple.backupd-helper | head -12"
s ls -l /System/Library/LaunchDaemons/com.apple.backupd.plist /System/Library/CoreServices/backupd.bundle/Contents/Resources
for l in com.apple.backupd com.apple.backupd-helper; do s sudo launchctl enable system/$l; s sudo launchctl bootstrap system /System/Library/LaunchDaemons/$l.plist; s sudo launchctl kickstart system/$l; done; sleep 2
s sudo tmutil localsnapshot; s sudo tmutil snapshot; s tmutil listlocalsnapshots /System/Volumes/Data
hdiutil create -size 2g -fs APFS -volname TMDisk /tmp/tm.dmg >/dev/null; hdiutil attach /tmp/tm.dmg >/dev/null; sudo diskutil enableOwnership /Volumes/TMDisk
s sudo tmutil setdestination /Volumes/TMDisk; s sudo tmutil destinationinfo; s sudo tmutil enable; s sudo tmutil localsnapshot; s tmutil listlocalsnapshots /System/Volumes/Data
s bash -c "log show --last 1m --predicate 'process == \"backupd\" || process == \"tmutil\"' --style compact | tail -25"
exit 0
