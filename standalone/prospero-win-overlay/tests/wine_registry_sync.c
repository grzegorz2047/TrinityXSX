/* SPDX-License-Identifier: LGPL-2.1-or-later */
/* Preloaded into the PC's wineserver by tests/test_wine_registry_sync.py: it
 * writes one line to the file PW_TEST_REGISTRY_LOG names for each registry file
 * that is renamed into place, saying whether everything in the file had been
 * synced by then. PW_TEST_FSYNC_ERRNO makes fsync fail with that error. */
#define _GNU_SOURCE
#include <dlfcn.h>
#include <errno.h>
#include <fcntl.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>
#include <unistd.h>

static struct stat synced; /* the file last synced, as it was then */

int fsync(int fd)
{
    static int (*real_fsync)(int);
    const char *error = getenv("PW_TEST_FSYNC_ERRNO");

    if (error) {
        errno = atoi(error);
        return -1;
    }
    if (!real_fsync) real_fsync = (int (*)(int))dlsym(RTLD_NEXT, "fsync");
    if (fstat(fd, &synced)) synced.st_ino = 0;
    return real_fsync(fd);
}

int rename(const char *from, const char *to)
{
    static int (*real_rename)(const char *, const char *);
    const char *log = getenv("PW_TEST_REGISTRY_LOG");
    size_t length = strlen(to);
    struct stat st;

    if (!real_rename) real_rename = (int (*)(const char *, const char *))dlsym(RTLD_NEXT, "rename");
    if (log && length > 4 && !strcmp(to + length - 4, ".reg") && !stat(from, &st)) {
        char line[256];
        int whole = st.st_ino == synced.st_ino && st.st_dev == synced.st_dev && st.st_size == synced.st_size;
        int size = snprintf(line, sizeof(line), "%s %s\n", to, whole ? "synced" : "not-synced");
        int fd = open(log, O_WRONLY | O_CREAT | O_APPEND, 0644);
        if (fd < 0 || write(fd, line, (size_t)size) != size) abort();
        close(fd);
    }
    return real_rename(from, to);
}
