// Linux fixture launcher. Only run with the trusted, disposable test tree.
// Landlock ABI 3 covers file contents and truncation, not all metadata or IPC.
#define _GNU_SOURCE
#include <errno.h>
#include <fcntl.h>
#include <linux/audit.h>
#include <linux/filter.h>
#include <linux/landlock.h>
#include <linux/seccomp.h>
#include <stddef.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/prctl.h>
#include <sys/stat.h>
#include <sys/syscall.h>
#include <unistd.h>

#define CHECK(expr) do { if ((expr) < 0) { perror(#expr); exit(125); } } while (0)
#define DENY(n) BPF_JUMP(BPF_JMP | BPF_JEQ | BPF_K, SYS_##n, 0, 1), \
                BPF_STMT(BPF_RET | BPF_K, SECCOMP_RET_ERRNO | EPERM)

static void filter(void) {
#if defined(__x86_64__)
    unsigned arch = AUDIT_ARCH_X86_64;
#elif defined(__aarch64__)
    unsigned arch = AUDIT_ARCH_AARCH64;
#else
#error "Unsupported Linux test architecture"
#endif
    struct sock_filter rules[] = {
        BPF_STMT(BPF_LD | BPF_W | BPF_ABS, offsetof(struct seccomp_data, arch)),
        BPF_JUMP(BPF_JMP | BPF_JEQ | BPF_K, arch, 1, 0),
        BPF_STMT(BPF_RET | BPF_K, SECCOMP_RET_KILL_PROCESS),
        BPF_STMT(BPF_LD | BPF_W | BPF_ABS, offsetof(struct seccomp_data, nr)),
        BPF_JUMP(BPF_JMP | BPF_JGE | BPF_K, 0x40000000, 0, 1), // x32
        BPF_STMT(BPF_RET | BPF_K, SECCOMP_RET_KILL_PROCESS),
        DENY(socket), DENY(connect), DENY(io_uring_setup), DENY(ptrace),
        DENY(process_vm_readv), DENY(process_vm_writev), DENY(pidfd_getfd),
        BPF_STMT(BPF_RET | BPF_K, SECCOMP_RET_ALLOW),
    };
    struct sock_fprog program = {sizeof rules / sizeof rules[0], rules};
    CHECK(prctl(PR_SET_SECCOMP, SECCOMP_MODE_FILTER, &program));
}

int main(int argc, char **argv) {
    // All arguments after the project are read-only runtime directories, then -- and Pi.
    if (argc < 6 || syscall(SYS_landlock_create_ruleset, NULL, 0, LANDLOCK_CREATE_RULESET_VERSION) < 3)
        return 125;
    struct landlock_ruleset_attr rules = {.handled_access_fs = (1ULL << 15) - 1};
    int fd = syscall(SYS_landlock_create_ruleset, &rules, sizeof rules, 0);
    CHECK(fd);
    int i = 1;
    for (; i < argc && strcmp(argv[i], "--"); i++) {
        struct landlock_path_beneath_attr grant = {
            .parent_fd = open(argv[i], O_PATH | O_CLOEXEC),
            .allowed_access = i == 1 ? rules.handled_access_fs :
                LANDLOCK_ACCESS_FS_READ_FILE | LANDLOCK_ACCESS_FS_READ_DIR | LANDLOCK_ACCESS_FS_EXECUTE,
        };
        CHECK(grant.parent_fd);
        struct stat st;
        CHECK(fstat(grant.parent_fd, &st));
        if (!S_ISDIR(st.st_mode))
            grant.allowed_access = LANDLOCK_ACCESS_FS_READ_FILE |
                (strcmp(argv[i], "/dev/null") == 0 ? LANDLOCK_ACCESS_FS_WRITE_FILE : 0);
        CHECK(syscall(SYS_landlock_add_rule, fd, LANDLOCK_RULE_PATH_BENEATH, &grant, 0));
        CHECK(close(grant.parent_fd));
    }
    if (++i >= argc) return 125;
    CHECK(prctl(PR_SET_NO_NEW_PRIVS, 1, 0, 0, 0));
    CHECK(syscall(SYS_landlock_restrict_self, fd, 0));
    // The parent supplies exactly one model request channel at fd 3.
    CHECK(close_range(4, ~0U, 0));
    filter();
    execv(argv[i], argv + i);
    perror("execv");
    return 125;
}
