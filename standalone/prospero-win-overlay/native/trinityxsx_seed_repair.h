/* SPDX-License-Identifier: MIT */
/* Repairs for a Wine prefix that an older TrinityXSX package set up without its 32-bit half and
 * without DXVK. Missing files are copied by the runner; these helpers cover the two things a copy
 * of missing files cannot repair: Wine DLLs that stand where a native DLL belongs, and registry
 * keys. Only for use before Wine starts, as wineserver rewrites system.reg. */
#ifndef TRINITYXSX_SEED_REPAIR_H
#define TRINITYXSX_SEED_REPAIR_H

#include <errno.h>
#include <fcntl.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>
#include <unistd.h>

#ifndef O_NOFOLLOW
#define O_NOFOLLOW 0
#endif
#ifndef O_BINARY
#define O_BINARY 0
#endif

/* 1 for a DLL that Wine built, 0 for another PE file, -1 for anything else. winebuild writes the
 * text behind the DOS header; Wine itself tells builtin from native DLLs by it. */
static int trinityxsx_wine_builtin(const char *path)
{
    static const char builtin[] = "Wine builtin DLL", placeholder[] = "Wine placeholder DLL";
    char head[0x40 + sizeof(placeholder)] = { 0 };
    int fd = open(path, O_RDONLY | O_NOFOLLOW | O_BINARY);
    if (fd < 0) return -1;
    size_t have = 0;
    while (have < sizeof(head)) {
        ssize_t n = read(fd, head + have, sizeof(head) - have);
        if (n < 0 && errno == EINTR) continue;
        if (n <= 0) break;
        have += (size_t)n;
    }
    close(fd);
    if (have < sizeof(head) || head[0] != 'M' || head[1] != 'Z') return -1;
    return !memcmp(head + 0x40, builtin, sizeof(builtin) - 1) ||
           !memcmp(head + 0x40, placeholder, sizeof(placeholder) - 1);
}

/* One "[key] time" section of a Wine registry file, with its values. */
typedef struct {
    const char *key;
    size_t key_length;
    const char *text;
    size_t length;
} TrinityxsxRegSection;

static int trinityxsx_reg_lower(char c) { return c >= 'A' && c <= 'Z' ? c - 'A' + 'a' : (unsigned char)c; }

static int trinityxsx_reg_compare(const void *a, const void *b)
{
    const TrinityxsxRegSection *x = a, *y = b;
    size_t n = x->key_length < y->key_length ? x->key_length : y->key_length;
    for (size_t i = 0; i < n; i++) {
        int d = trinityxsx_reg_lower(x->key[i]) - trinityxsx_reg_lower(y->key[i]);
        if (d) return d;
    }
    return x->key_length < y->key_length ? -1 : x->key_length > y->key_length;
}

/* The keys only 32-bit programs see. The file escapes a backslash as two. */
static int trinityxsx_reg_is_32bit(const TrinityxsxRegSection *s)
{
    static const char *const roots[] = { "software\\\\wow6432node", "software\\\\classes\\\\wow6432node" };
    for (size_t r = 0; r < sizeof(roots) / sizeof(roots[0]); r++) {
        size_t n = strlen(roots[r]), i = 0;
        if (s->key_length < n) continue;
        while (i < n && trinityxsx_reg_lower(s->key[i]) == roots[r][i]) i++;
        if (i == n && (s->key_length == n || s->key[n] == '\\')) return 1;
    }
    return 0;
}

/* The sections of text, in file order. NULL with *count 0 when there is no memory. */
static TrinityxsxRegSection *trinityxsx_reg_sections(const char *text, size_t size, size_t *count)
{
    size_t total = 0;
    for (size_t i = 0; i < size; i++) total += text[i] == '[' && (i == 0 || text[i - 1] == '\n');
    TrinityxsxRegSection *list = calloc(total + 1, sizeof(*list));
    *count = 0;
    if (!list) return NULL;
    for (size_t i = 0; i < size;) {
        const char *line = text + i, *newline = memchr(line, '\n', size - i);
        size_t length = newline ? (size_t)(newline - line) : size - i;
        if (length && line[0] == '[') {
            size_t end = length;
            while (end > 1 && line[end - 1] != ']') end--;
            if (*count) list[*count - 1].length = (size_t)(line - list[*count - 1].text);
            list[*count].text = line;
            list[*count].key = line + 1;
            list[*count].key_length = end > 1 ? end - 2 : length - 1;
            ++*count;
        }
        i += length + (newline ? 1 : 0);
    }
    if (*count) list[*count - 1].length = (size_t)(text + size - list[*count - 1].text);
    return list;
}

/* have plus every 32-bit key of seed that it lacks. Keys that exist stay exactly as they are.
 * Returns how many were added with *out from malloc, 0 when nothing is missing, -1 with errno. */
static int trinityxsx_reg_add_32bit(const char *seed, size_t seed_size, const char *have, size_t have_size,
                                    char **out, size_t *out_size)
{
    static const char header[] = "WINE REGISTRY Version 2\n";
    const size_t header_size = sizeof(header) - 1;
    *out = NULL;
    *out_size = 0;
    /* an empty or foreign file is another problem, not one to hide under half a registry */
    if (seed_size < header_size || have_size < header_size || memcmp(seed, header, header_size) ||
        memcmp(have, header, header_size)) {
        errno = EINVAL;
        return -1;
    }
    size_t seed_count, have_count, grow = 2;
    TrinityxsxRegSection *from = trinityxsx_reg_sections(seed, seed_size, &seed_count);
    TrinityxsxRegSection *old = trinityxsx_reg_sections(have, have_size, &have_count);
    int added = -1;
    if (!from || !old) goto done;
    qsort(old, have_count, sizeof(*old), trinityxsx_reg_compare);
    size_t missing = 0;
    for (size_t i = 0; i < seed_count; i++) {
        if (!trinityxsx_reg_is_32bit(&from[i]) ||
            bsearch(&from[i], old, have_count, sizeof(*old), trinityxsx_reg_compare)) continue;
        grow += from[i].length + 1;
        from[missing++] = from[i];
    }
    added = 0;
    if (!missing) goto done;
    char *text = malloc(have_size + grow);
    if (!text) {
        added = -1;
        goto done;
    }
    memcpy(text, have, have_size);
    size_t at = have_size;
    if (text[at - 1] != '\n') text[at++] = '\n';
    if (text[at - 2] != '\n') text[at++] = '\n';
    for (size_t i = 0; i < missing; i++) {
        memcpy(text + at, from[i].text, from[i].length);
        at += from[i].length;
        if (text[at - 1] != '\n') text[at++] = '\n';
    }
    *out = text;
    *out_size = at;
    added = (int)missing;
done:
    free(from);
    free(old);
    if (added < 0) errno = ENOMEM;
    return added;
}

static char *trinityxsx_read_whole(const char *path, size_t *size)
{
    struct stat info;
    int fd = open(path, O_RDONLY | O_NOFOLLOW | O_BINARY);
    if (fd < 0) return NULL;
    char *text = NULL;
    int error = EINVAL;
    if (fstat(fd, &info) == 0 && S_ISREG(info.st_mode) && info.st_size > 0 && info.st_size < 256L * 1024 * 1024) {
        size_t want = (size_t)info.st_size, have = 0;
        text = malloc(want);
        error = ENOMEM;
        while (text && have < want) {
            ssize_t n = read(fd, text + have, want - have);
            if (n < 0 && errno == EINTR) continue;
            if (n <= 0) {
                error = n < 0 ? errno : EIO;
                free(text);
                text = NULL;
                break;
            }
            have += (size_t)n;
        }
        *size = want;
    }
    close(fd);
    if (!text) errno = error;
    return text;
}

/* Through a flushed temporary file, so that a power cut leaves the old or the new file. */
static int trinityxsx_write_whole(const char *path, const char *text, size_t size)
{
    char tmp[1024];
    if (snprintf(tmp, sizeof(tmp), "%s.tmp", path) >= (int)sizeof(tmp)) {
        errno = ENAMETOOLONG;
        return -1;
    }
    (void)unlink(tmp);
    int fd = open(tmp, O_WRONLY | O_CREAT | O_EXCL | O_NOFOLLOW | O_BINARY, 0666);
    if (fd < 0) return -1;
    size_t done = 0;
    while (done < size) {
        ssize_t n = write(fd, text + done, size - done);
        if (n < 0 && errno == EINTR) continue;
        if (n <= 0) break;
        done += (size_t)n;
    }
    int error = errno, failed = done < size || fsync(fd) != 0;
    if (failed && done == size) error = errno;
    if (close(fd) != 0 && !failed) {
        error = errno;
        failed = 1;
    }
    if (!failed && rename(tmp, path) == 0) return 0;
    if (!failed) error = errno;
    (void)unlink(tmp);
    errno = error;
    return -1;
}

/* Give the registry file at path the 32-bit keys of the seed's file that it lacks, keeping the old
 * file at backup. Returns the number of keys added, or -1 with errno and path unchanged. */
static int trinityxsx_repair_registry(const char *seed_path, const char *path, const char *backup)
{
    size_t seed_size = 0, size = 0, new_size = 0;
    char *text = NULL, *seed = trinityxsx_read_whole(seed_path, &seed_size);
    char *have = seed ? trinityxsx_read_whole(path, &size) : NULL;
    int added = have ? trinityxsx_reg_add_32bit(seed, seed_size, have, size, &text, &new_size) : -1;
    if (added > 0 && (trinityxsx_write_whole(backup, have, size) != 0 ||
                      trinityxsx_write_whole(path, text, new_size) != 0)) added = -1;
    int error = errno;
    free(text);
    free(have);
    free(seed);
    errno = error;
    return added;
}

#endif
