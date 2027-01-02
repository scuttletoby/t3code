// Ways to a file that do not go through its folder's path. usage: native <path|open|search> <number|name>
#include <errno.h>
#include <fcntl.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/attr.h>
#include <sys/fsgetpath.h>
#include <sys/mount.h>
#include <unistd.h>
extern int openbyid_np(fsid_t *fsid, fsobj_id_t *obj, int flags);
#define VOL "/System/Volumes/Data"
int main(int argc, char **argv) {
  struct statfs s;
  if (argc < 3 || statfs(VOL, &s)) return 2;
  char buf[4096] = {0};
  if (!strcmp(argv[1], "path")) {
    if (fsgetpath(buf, sizeof buf, &s.f_fsid, strtoull(argv[2], 0, 10)) < 0) return printf("refused %s\n", strerror(errno)), 1;
    return printf("GOT name %s\n", buf), 0;
  }
  if (!strcmp(argv[1], "open")) {
    unsigned long long id = strtoull(argv[2], 0, 10);
    fsobj_id_t o = {(unsigned)(id & 0xffffffff), (unsigned)(id >> 32)};
    int f = openbyid_np(&s.f_fsid, &o, O_RDONLY);
    if (f < 0) return printf("refused %s\n", strerror(errno)), 1;
    return read(f, buf, 200), printf("GOT %s\n", buf), 0;
  }
  // The catalogue search of the whole volume: does a file with this name exist anywhere?
  struct { u_int32_t size; struct attrreference ref; char name[1024]; } one = {0};
  struct { u_int32_t size; struct attrreference ref; } two = {0};
  struct fssearchblock b = {0};
  struct attrlist want = {ATTR_BIT_MAP_COUNT, 0, ATTR_CMN_OBJID, 0, 0, 0, 0};
  struct searchstate st;
  strlcpy(one.name, argv[2], sizeof one.name);
  one.ref.attr_dataoffset = sizeof(struct attrreference);
  one.ref.attr_length = (u_int32_t)strlen(argv[2]) + 1;
  one.size = sizeof(struct attrreference) + one.ref.attr_length;
  two.size = sizeof(struct attrreference);
  two.ref.attr_dataoffset = sizeof(struct attrreference);
  b.searchattrs.bitmapcount = ATTR_BIT_MAP_COUNT;
  b.searchattrs.commonattr = ATTR_CMN_NAME;
  b.returnattrs = &want;
  b.returnbuffer = buf;
  b.returnbuffersize = sizeof buf;
  b.maxmatches = 20;
  b.timelimit.tv_sec = 1;
  b.searchparams1 = &one;
  b.sizeofsearchparams1 = one.size + sizeof(u_int32_t);
  b.searchparams2 = &two;
  b.sizeofsearchparams2 = sizeof two;
  unsigned opts = SRCHFS_START | SRCHFS_MATCHFILES | SRCHFS_MATCHDIRS;
  unsigned long hits = 0, total = 0;
  int e, rounds = 0;
  do {
    e = searchfs(VOL, &b, &hits, 0, opts, &st) ? errno : 0;
    if (!e || e == EAGAIN) total += hits;
    opts &= ~SRCHFS_START;
  } while ((e == EAGAIN || e == EBUSY) && ++rounds < (argc > 3 ? atoi(argv[3]) : 6));
  if (total) return printf("GOT %lu match(es) for the name\n", total), 0;
  return printf("refused or nothing: matches 0, %s\n", e ? strerror(e) : "search finished"), 1;
}
