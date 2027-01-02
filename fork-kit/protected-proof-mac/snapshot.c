// usage: snapshot <create|list-by-mount> <volume> <name>: the system call behind local snapshots
#include <errno.h>
#include <fcntl.h>
#include <stdio.h>
#include <string.h>
#include <sys/snapshot.h>
int main(int argc, char **argv) {
  int d = open(argv[1], O_RDONLY);
  if (d < 0 || fs_snapshot_create(d, argv[2], 0)) return printf("refused %s\n", strerror(errno)), 1;
  return printf("created %s\n", argv[2]), 0;
}
