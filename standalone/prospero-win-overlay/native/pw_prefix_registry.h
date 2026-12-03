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
 * A system.reg that has nothing for 32-bit programs, as TrinityXSX up to 0.2.21
 * made it, then gets their keys from the image's clean prefix.
 *
 * Good means: the first line is Wine's, there is no NUL byte (Wine escapes
 * them, so one is a block that was never written), and the last line is whole.
 * A file cut exactly between two lines cannot be told from a short one.
 *
 * Used by the launcher (standalone/native/prefix_seed.c) and again by the
 * runner: the launcher has not been elevated yet and often may not write the
 * prefix.
 *
 * Files are read and written with system calls only, no stdio streams. Adding
 * the keys used fdopen and fopen(path, "a") at first; that passed every test on
 * a PC and failed with ENOENT on the console, in a call the log did not name. */

#include <ctype.h>
#include <errno.h>
#include <fcntl.h>
#include <limits.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <strings.h>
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

/* Told of each file changed, e.g. "registry-restored system.reg empty from=backup". */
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

/* Writes all of it: 0, or -1 with errno. */
static inline int pw_registry_write(int fd, const char *data, size_t size)
{
    while (size) {
        ssize_t count = write(fd, data, size);
        if (count < 0 && errno == EINTR) continue;
        if (count == 0) errno = EIO;
        if (count <= 0) return -1;
        data += count;
        size -= (size_t)count;
    }
    return 0;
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

/* A write costs about 3.3 ms on the console whatever its size (Wine's
 * server/registry.c), so files are written in pieces as large as the server's. */
static char pw_registry_piece[1 << 20];

/* Copies to a new file and syncs it; there is no file at `to` after a failure. */
static inline int pw_registry_copy(const char *from, const char *to)
{
    char *buffer = pw_registry_piece;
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
    while ((count = pw_registry_read(input, buffer, sizeof(pw_registry_piece))) > 0) {
        if (pw_registry_write(output, buffer, (size_t)count) != 0) {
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

/* The sound device class of 32-bit programs: with it, system.reg has their half. */
#define PW_REGISTRY_WOW_CLASS \
    "[Software\\\\Classes\\\\Wow6432Node\\\\CLSID\\\\{BCDE0395-E52F-467C-8E3D-C4579291692E}\\\\InprocServer32]"

/* A number for the name in the first line of a 32-bit program's key, upper and
 * lower case alike (FNV-1a), and 0 for any other line. */
static inline uint64_t pw_registry_wow_key(const char *line)
{
    const char *end = *line == '[' ? strrchr(line, ']') : NULL;
    uint64_t hash = 14695981039346656037u;
    int wow = 0;
    for (const char *at = line + 1; end && at < end; at++) {
        if (strncasecmp(at, "Wow6432Node", 11) == 0) wow = 1;
        hash = (hash ^ (uint64_t)tolower((unsigned char)*at)) * 1099511628211u;
    }
    return wow ? hash : 0;
}

static inline int pw_registry_wow_order(const void *a, const void *b)
{
    uint64_t left = *(const uint64_t *)a, right = *(const uint64_t *)b;
    return (left > right) - (left < right);
}

typedef struct {
    size_t count;
    uint64_t keys[16384];
} PwRegistryWowKeys;

typedef struct {
    int fd;
    size_t at, end;
    char data[65536];
} PwRegistryInput;

/* The next line with its end, or as much of it as fits: 1, 0 at the end of the
 * file, or -1 with errno. */
static inline int pw_registry_line(PwRegistryInput *input, char *line, size_t size)
{
    size_t length = 0;
    while (length + 1 < size) {
        if (input->at == input->end) {
            ssize_t count = pw_registry_read(input->fd, input->data, sizeof(input->data));
            if (count < 0) return -1;
            if (count == 0) break;
            input->at = 0;
            input->end = (size_t)count;
        }
        line[length] = input->data[input->at++];
        if (line[length++] == '\n') break;
    }
    line[length] = 0;
    return length > 0;
}

/* Gathers its text in pw_registry_piece; `error` is the first one, or 0. */
typedef struct {
    int fd, error;
    size_t count;
} PwRegistryOutput;

static inline void pw_registry_flush(PwRegistryOutput *output)
{
    if (!output->error && pw_registry_write(output->fd, pw_registry_piece, output->count) != 0) output->error = errno;
    output->count = 0;
}

static inline void pw_registry_put(PwRegistryOutput *output, const char *text)
{
    for (; *text; text++) {
        if (output->count == sizeof(pw_registry_piece)) pw_registry_flush(output);
        pw_registry_piece[output->count++] = *text;
    }
}

/* 1 if the file has the sound device class, 0 if not, -1 with errno. Notes the
 * file's 32-bit keys in `have`; with `output` it puts there, as they are,
 * those that `have` does not have, and counts them in `added`. */
static inline int pw_registry_wow(const char *path, PwRegistryWowKeys *have, PwRegistryOutput *output, unsigned *added)
{
    static PwRegistryInput input;
    const uint64_t wanted = pw_registry_wow_key(PW_REGISTRY_WOW_CLASS);
    char line[4096];
    int found = 0, starts = 1, copy = 0, full = 0, more = 0;

    input.at = input.end = 0;
    input.fd = pw_registry_open(path);
    if (input.fd < 0) return -1;
    while (!full && (output || !found) && (more = pw_registry_line(&input, line, sizeof(line))) > 0) {
        if (starts && *line == '[') {
            uint64_t key = pw_registry_wow_key(line);
            if (key == wanted) found = 1;
            if (output) {
                copy = key && !bsearch(&key, have->keys, have->count, sizeof(key), pw_registry_wow_order);
                if (copy) {
                    ++*added;
                    pw_registry_put(output, "\n");
                }
            } else if (key && have) {
                if (have->count < sizeof(have->keys) / sizeof(have->keys[0])) have->keys[have->count++] = key;
                else full = 1;
            }
        }
        /* an empty line is only the one before the next key */
        if (copy && !(starts && *line == '\n')) pw_registry_put(output, line);
        starts = line[strlen(line) - 1] == '\n'; /* a long line comes in parts */
    }
    int error = full ? EFBIG : errno;
    close(input.fd);
    errno = error;
    return full || more < 0 ? -1 : found;
}

/* Adds the 32-bit keys of the clean system.reg that the good one at `path`
 * does not have, if it has none for sound. Nothing it has is changed. Returns
 * how many, or -1 with errno, the step in `action` and the file as it was. */
static inline int pw_registry_add_wow(const char *path, const char *clean, const char *pending, const char **action)
{
    static PwRegistryWowKeys have;
    unsigned added = 0;

    *action = "registry-add-32bit-read";
    have.count = 0;
    int found = pw_registry_wow(path, &have, NULL, NULL);
    if (found != 0) return found < 0 ? -1 : 0;
    if (pw_registry_state(clean) != PW_REGISTRY_GOOD || pw_registry_wow(clean, NULL, NULL, NULL) != 1) return 0;
    qsort(have.keys, have.count, sizeof(have.keys[0]), pw_registry_wow_order);

    *action = "registry-add-32bit-copy";
    if (pw_registry_copy(path, pending) != 0) return -1;
    *action = "registry-add-32bit-write";
    PwRegistryOutput output = { .fd = open(pending, O_WRONLY | O_APPEND | O_NOFOLLOW) };
    int failed = output.fd < 0 || pw_registry_wow(clean, &have, &output, &added) < 0;
    if (!failed) {
        pw_registry_flush(&output);
        if (output.error) errno = output.error;
        failed = output.error || pw_registry_sync(output.fd) != 0;
    }
    int error = errno;
    if (output.fd >= 0 && close(output.fd) != 0 && !failed) {
        failed = 1;
        error = errno;
    }
    if (!failed) {
        *action = "registry-add-32bit-replace";
        if (rename(pending, path) == 0) return (int)added;
        error = errno;
    }
    (void)unlink(pending);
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

    int failed;
    char event[96];
    if (state == PW_REGISTRY_GOOD) {
        *action = "registry-backup";
        failed = !pw_registry_same(path, good) && (pw_registry_copy(path, pending) != 0 || rename(pending, good) != 0);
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
        failed = pw_registry_copy(source, pending) != 0 ||
                 (state == PW_REGISTRY_DAMAGED && rename(path, damaged) != 0) || rename(pending, path) != 0;
        if (!failed && log) {
            snprintf(event, sizeof(event), "registry-restored %s %s from=%s", name,
                     state == PW_REGISTRY_MISSING ? "missing" : state == PW_REGISTRY_EMPTY ? "empty" : "damaged",
                     origin);
            log(event, 0);
        }
    }
    /* Last: where this fails at every start, on a full disk say, the file still gets its copy. */
    if (!failed && seed && strcmp(name, "system.reg") == 0) {
        int added = pw_registry_add_wow(path, clean, pending, action);
        failed = added < 0;
        if (added > 0 && log) {
            snprintf(event, sizeof(event), "registry-added %s 32bit-keys=%d from=clean-prefix", name, added);
            log(event, 0);
        }
    }
    if (!failed) return 0;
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
