/* SPDX-License-Identifier: LGPL-2.1-or-later
 * Preloaded under the PC's Wine by tests/test_wine_commit_no_memory.py: makes
 * the host behave as the PS5 does when no direct memory is left. There a page
 * that becomes accessible needs direct memory behind it, and mprotect fails
 * with ENOMEM (wine/ps5/pw_wine_dmem_ps5.c). Here mprotect fails so for any
 * access to a page in a window of addresses, while the file named by
 * PW_TEST_MPROTECT_FAIL exists and holds the window's start and size in
 * hexadecimal (the test program writes it). Making pages inaccessible works.
 *
 * userfaultfd is refused, so Wine keeps write watches itself, as on the PS5.
 *
 * Build it with -fno-stack-protector. A fault in a 32-bit thread enters Wine
 * with %fs still on the 32-bit TEB, and Wine moves it back to the host thread
 * through syscall(): a stack canary read before that call would not match the
 * one checked after it. */
#define _GNU_SOURCE
#include <dlfcn.h>
#include <errno.h>
#include <fcntl.h>
#include <stdarg.h>
#include <stdint.h>
#include <stdlib.h>
#include <sys/mman.h>
#include <sys/syscall.h>
#include <unistd.h>

static const char *window_file;
static int (*real_mprotect)(void *, size_t, int);
static long (*real_syscall)(long, ...);

__attribute__((constructor)) static void init(void)
{
    window_file = getenv("PW_TEST_MPROTECT_FAIL");
    real_mprotect = (int (*)(void *, size_t, int))dlsym(RTLD_NEXT, "mprotect");
    real_syscall = (long (*)(long, ...))dlsym(RTLD_NEXT, "syscall");
}

/* Hexadecimal number at *text, which moves past it and the blanks after it.
 * Only what a signal handler may call: mprotect runs in Wine's fault handler. */
static int hex(const char **text, uintptr_t *value)
{
    const char *at = *text;
    int digits = 0;

    *value = 0;
    for (;; at++, digits++) {
        int digit = *at >= '0' && *at <= '9' ? *at - '0' :
                    *at >= 'a' && *at <= 'f' ? *at - 'a' + 10 : -1;
        if (digit < 0) break;
        *value = *value * 16 + (uintptr_t)digit;
    }
    while (*at == ' ' || *at == '\n') at++;
    *text = at;
    return digits > 0;
}

static int in_window(uintptr_t address, size_t bytes)
{
    char text[64];
    const char *at = text;
    uintptr_t start, size;
    ssize_t count;
    int fd;

    if (!window_file || (fd = open(window_file, O_RDONLY | O_CLOEXEC)) < 0) return 0;
    count = read(fd, text, sizeof(text) - 1);
    close(fd);
    if (count <= 0) return 0;
    text[count] = 0;
    if (!hex(&at, &start) || !hex(&at, &size)) return 0;
    return address < start + size && address + bytes > start;
}

int mprotect(void *address, size_t bytes, int protection)
{
    int error = errno;

    if (protection != PROT_NONE && in_window((uintptr_t)address, bytes)) {
        errno = ENOMEM;
        return -1;
    }
    errno = error;
    if (!real_mprotect) real_mprotect = (int (*)(void *, size_t, int))dlsym(RTLD_NEXT, "mprotect");
    return real_mprotect(address, bytes, protection);
}

long syscall(long number, ...)
{
    long args[6];
    va_list list;
    int i;

#ifdef SYS_userfaultfd
    if (number == SYS_userfaultfd) {
        errno = ENOSYS;
        return -1;
    }
#endif
    va_start(list, number);
    for (i = 0; i < 6; i++) args[i] = va_arg(list, long);
    va_end(list);
    if (!real_syscall) real_syscall = (long (*)(long, ...))dlsym(RTLD_NEXT, "syscall");
    return real_syscall(number, args[0], args[1], args[2], args[3], args[4], args[5]);
}
