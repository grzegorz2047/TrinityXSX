/* SPDX-License-Identifier: MIT */
#ifndef PW_PREFIX_REGISTRY_H
#define PW_PREFIX_REGISTRY_H

/* Keeps a Wine prefix's registry files usable from one start to the next.
 * Wine does not start with a system.reg that is empty or cut, as a power loss
 * can leave it: the server takes the prefix for a 32-bit one and gives up.
 *
 * Call pw_prefix_registry_keep before Wine starts, while nothing else writes
 * the prefix. A file that is good is copied to <name>.good; one that is
 * missing, empty or damaged is restored from <name>.good, or from the clean
 * prefix of the image when there is no good copy. A damaged file that is not
 * empty is kept as <name>.damaged. Nothing else in the prefix is touched.
 *
 * Good means: the first line is Wine's, there is no NUL byte (Wine escapes
 * them, so one is a block that was never written), and the last line is whole.
 * A file cut exactly between two lines cannot be told from a short one.
 *
 * Used by the launcher (standalone/native/prefix_seed.c) and again by the
 * runner: the launcher has not been elevated yet and often may not write the
 * prefix. */

#include <errno.h>
#include <fcntl.h>
#include <limits.h>
#include <stdio.h>
#include <string.h>
#include <sys/stat.h>
#include <unistd.h>

#ifndef PATH_MAX
#define PATH_MAX 1024
#endif

typedef enum {
    PW_REGISTRY_GOOD,
    PW_REGISTRY_MISSING,
    PW_REGISTRY_EMPTY,
    PW_REGISTRY_DAMAGED,
    PW_REGISTRY_UNREADABLE, /* errno says why; left alone */
} PwRegistryState;

/* Told of each file restored, e.g. "registry-restored system.reg empty from=backup". */
typedef void (*PwRegistryLog)(const char *event, int status);

static inline int pw_registry_open(const char *path)
{
    struct stat info;
    int fd = open(path, O_RDONLY | O_NOFOLLOW | O_NONBLOCK);
    if (fd < 0) return -1;
    if (fstat(fd, &info) == 0 && S_ISREG(info.st_mode)) return fd;
    close(fd);
    errno = EINVAL;
    return -1;
}

/* Fills the buffer except at the end of the file. */
static inline ssize_t pw_registry_read(int fd, char *buffer, size_t size)
{
    size_t total = 0;
    while (total < size) {
        ssize_t count = read(fd, buffer + total, size - total);
        if (count < 0 && errno == EINTR) continue;
        if (count < 0) return -1;
        if (count == 0) break;
        total += (size_t)count;
    }
    return (ssize_t)total;
}

static inline PwRegistryState pw_registry_state(const char *path)
{
    static const char header[] = "WINE REGISTRY Version 2";
    const size_t header_length = sizeof(header) - 1;
    PwRegistryState state = PW_REGISTRY_EMPTY;
    char buffer[8192], last = 0;
    ssize_t count;

    int fd = pw_registry_open(path);
    if (fd < 0) return errno == ENOENT ? PW_REGISTRY_MISSING : PW_REGISTRY_UNREADABLE;
    while ((count = pw_registry_read(fd, buffer, sizeof(buffer))) > 0) {
        if (state == PW_REGISTRY_EMPTY) { /* the first block */
            int whole = (size_t)count > header_length && memcmp(buffer, header, header_length) == 0 &&
                        (buffer[header_length] == '\n' || buffer[header_length] == '\r');
            state = whole ? PW_REGISTRY_GOOD : PW_REGISTRY_DAMAGED;
        }
        if (memchr(buffer, 0, (size_t)count)) state = PW_REGISTRY_DAMAGED;
        last = buffer[count - 1];
    }
    int error = errno;
    close(fd);
    errno = error;
    if (count < 0) return PW_REGISTRY_UNREADABLE;
    if (state == PW_REGISTRY_GOOD && last != '\n') state = PW_REGISTRY_DAMAGED;
    return state;
}

static inline int pw_registry_same(const char *a, const char *b)
{
    char buffer_a[8192], buffer_b[8192];
    ssize_t count_a = -1, count_b = -1;
    int fd_a = pw_registry_open(a), fd_b = pw_registry_open(b);
    if (fd_a >= 0 && fd_b >= 0) {
        do {
            count_a = pw_registry_read(fd_a, buffer_a, sizeof(buffer_a));
            count_b = pw_registry_read(fd_b, buffer_b, sizeof(buffer_b));
        } while (count_a > 0 && count_a == count_b && memcmp(buffer_a, buffer_b, (size_t)count_a) == 0);
    }
    if (fd_a >= 0) close(fd_a);
    if (fd_b >= 0) close(fd_b);
    return count_a == 0 && count_b == 0;
}

/* Fails only when the data did not reach the disk: where a file cannot be
 * synced for another reason, a copy that is not synced beats none. */
static inline int pw_registry_sync(int fd)
{
    while (fsync(fd) != 0) {
        if (errno == EINTR) continue;
        return errno == EIO || errno == ENOSPC || errno == EDQUOT ? -1 : 0;
    }
    return 0;
}

/* Copies to a new file and syncs it; there is no file at `to` after a failure. */
static inline int pw_registry_copy(const char *from, const char *to)
{
    char buffer[8192];
    ssize_t count;

    int input = pw_registry_open(from);
    if (input < 0) return -1;
    (void)unlink(to);
    int output = open(to, O_WRONLY | O_CREAT | O_EXCL | O_NOFOLLOW, 0666);
    if (output < 0) {
        int error = errno;
        close(input);
        errno = error;
        return -1;
    }
    while ((count = pw_registry_read(input, buffer, sizeof(buffer))) > 0) {
        ssize_t written = 0;
        while (written < count) {
            ssize_t chunk = write(output, buffer + written, (size_t)(count - written));
            if (chunk < 0 && errno == EINTR) continue;
            if (chunk <= 0) break;
            written += chunk;
        }
        if (written < count) {
            count = -1;
            break;
        }
    }
    int failed = count < 0 || pw_registry_sync(output) != 0;
    int error = errno;
    close(input);
    if (close(output) != 0 && !failed) {
        failed = 1;
        error = errno;
    }
    if (!failed) return 0;
    (void)unlink(to);
    errno = error;
    return -1;
}

static inline int pw_registry_name(char *path, const char *directory, const char *name, const char *suffix)
{
    int length = snprintf(path, PATH_MAX, "%s/%s%s", directory, name, suffix);
    if (length > 0 && length < PATH_MAX) return 0;
    errno = ENAMETOOLONG;
    return -1;
}

/* One file. The replacement is whole and on the disk before anything that is
 * there is moved, and each step leaves a state the next start can repair. */
static inline int pw_registry_keep_file(const char *prefix, const char *seed, const char *name, PwRegistryLog log,
                                        const char **action)
{
    char path[PATH_MAX], good[PATH_MAX], pending[PATH_MAX], damaged[PATH_MAX], clean[PATH_MAX];

    *action = "registry-path";
    if (pw_registry_name(path, prefix, name, "") != 0 || pw_registry_name(good, prefix, name, ".good") != 0 ||
        pw_registry_name(pending, prefix, name, ".pending") != 0 ||
        pw_registry_name(damaged, prefix, name, ".damaged") != 0 ||
        (seed && pw_registry_name(clean, seed, name, "") != 0)) {
        return -1;
    }

    *action = "registry-read";
    PwRegistryState state = pw_registry_state(path);
    if (state == PW_REGISTRY_UNREADABLE) return -1;

    if (state == PW_REGISTRY_GOOD) {
        *action = "registry-backup";
        if (pw_registry_same(path, good)) return 0;
        if (pw_registry_copy(path, pending) != 0) return -1;
        if (rename(pending, good) == 0) return 0;
    } else {
        const char *source, *origin;
        if (pw_registry_state(good) == PW_REGISTRY_GOOD) {
            source = good;
            origin = "backup";
        } else if (seed && pw_registry_state(clean) == PW_REGISTRY_GOOD) {
            source = clean;
            origin = "clean-prefix";
        } else {
            *action = "registry-no-good-copy";
            errno = ENOENT;
            return -1;
        }
        *action = "registry-restore";
        if (pw_registry_copy(source, pending) != 0) return -1;
        if ((state != PW_REGISTRY_DAMAGED || rename(path, damaged) == 0) && rename(pending, path) == 0) {
            char event[96];
            snprintf(event, sizeof(event), "registry-restored %s %s from=%s", name,
                     state == PW_REGISTRY_MISSING ? "missing" : state == PW_REGISTRY_EMPTY ? "empty" : "damaged",
                     origin);
            if (log) log(event, 0);
            return 0;
        }
    }
    int error = errno;
    (void)unlink(pending);
    errno = error;
    return -1;
}

/* `seed` is the clean prefix, or NULL when it cannot be reached. All three
 * files are tried; returns 0, or -1 with the first failure's errno and what
 * failed in `failed`, e.g. "registry-restore user.reg". */
static inline int pw_prefix_registry_keep(const char *prefix, const char *seed, PwRegistryLog log, char *failed,
                                          size_t failed_size)
{
    static const char *const names[] = { "system.reg", "user.reg", "userdef.reg" };
    int first_error = 0;
    for (size_t i = 0; i < sizeof(names) / sizeof(names[0]); i++) {
        const char *action = "";
        if (pw_registry_keep_file(prefix, seed, names[i], log, &action) == 0 || first_error) continue;
        first_error = errno;
        snprintf(failed, failed_size, "%s %s", action, names[i]);
    }
    errno = first_error;
    return first_error ? -1 : 0;
}

#endif
