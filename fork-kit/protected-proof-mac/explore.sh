. /opt/lab/guard.sh
s() { echo "--- $*"; "$@" 2>&1 | head -${H:-25}; }
clang -o /tmp/snapshot /opt/lab/snapshot.c; printf '<plist version="1.0"><dict><key>com.apple.developer.vfs.snapshot</key><true/></dict></plist>' > /tmp/e.plist
s sudo /tmp/snapshot /System/Volumes/Data lab1; codesign -f -s - --entitlements /tmp/e.plist /tmp/snapshot; s sudo /tmp/snapshot /System/Volumes/Data lab2; s sudo diskutil apfs listSnapshots /System/Volumes/Data
hdiutil create -size 300m -fs APFS -volname LabDisk /tmp/lab.dmg >/dev/null; hdiutil attach /tmp/lab.dmg; s sudo /tmp/snapshot /Volumes/LabDisk lab3; s sudo tmutil localsnapshot /Volumes/LabDisk; s diskutil info /Volumes/LabDisk; s mount
echo S > /Volumes/LabDisk/f; s chmod +a "user:nobody deny read" /Volumes/LabDisk/f; s ls -led /Volumes/LabDisk /Volumes/LabDisk/f; s sudo -u nobody cat /Volumes/LabDisk/f
s sudo diskutil enableOwnership /Volumes/LabDisk; s mount; s sudo -u nobody cat /Volumes/LabDisk/f
exit 0
