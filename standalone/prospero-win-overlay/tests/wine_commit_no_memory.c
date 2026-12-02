/* SPDX-License-Identifier: LGPL-2.1-or-later
 * Memory the host cannot back (wine/patches/0994). On the PS5 a page that
 * becomes accessible needs direct memory behind it, and when none is left the
 * host's mprotect fails. A commit that fails so must leave its pages reserved,
 * and a fault Wine cannot resolve must reach the program instead of running
 * the faulting instruction again forever.
 *
 * Run by tests/test_wine_commit_no_memory.py under tests/wine_mprotect_fail.c,
 * which makes mprotect fail with ENOMEM in a window of addresses while the
 * file named on the command line holds the window ("armed"). The program
 * reserves its regions before anything else can take their addresses, and
 * arms one region at a time. A fault in the window is handled as a program
 * that frees a reserve on low memory would: the window is disarmed, a
 * reserved page is committed, and the access runs again. A watchdog ends the
 * program if a step does not finish, which is how the endless fault shows. */
#include <windows.h>
#include <stdio.h>
#include <string.h>

#define PAGE 0x1000
#define WINDOW 0x400000
#define REGION 0x10000
#define NO_MEMORY 0xc0000017u  /* STATUS_NO_MEMORY, an NTSTATUS: sign-extended in a ULONG_PTR */
#ifndef MEM_RESERVE_PLACEHOLDER
#define MEM_RESERVE_PLACEHOLDER 0x40000
#endif
#ifndef MEM_REPLACE_PLACEHOLDER
#define MEM_REPLACE_PLACEHOLDER 0x4000
#endif

typedef void *(WINAPI *virtual_alloc2_fn)(HANDLE, void *, SIZE_T, ULONG, ULONG, void *, ULONG);

static unsigned char *window;
static const char *arm_path;
static char arm_temp[MAX_PATH + 8];
static const char *volatile step = "start";
static volatile LONG seen;
static volatile DWORD seen_code, seen_params;
static volatile ULONG_PTR seen_info[3];

/* Arms a region by writing it into the shim's file (renamed into place, so
 * the shim never reads half of it), or disarms it (base NULL) by removing
 * the file. */
static int arm(const void *base, SIZE_T size)
{
    char text[64];
    HANDLE file;
    DWORD done;
    int ok;

    if (!base) return DeleteFileA(arm_path) || GetLastError() == ERROR_FILE_NOT_FOUND;
    snprintf(text, sizeof(text), "%llx %llx\n", (unsigned long long)(ULONG_PTR)base,
             (unsigned long long)size);
    file = CreateFileA(arm_temp, GENERIC_WRITE, 0, NULL, CREATE_ALWAYS, 0, NULL);
    if (file == INVALID_HANDLE_VALUE) return 0;
    ok = WriteFile(file, text, (DWORD)strlen(text), &done, NULL) && done == strlen(text);
    CloseHandle(file);
    return ok && MoveFileExA(arm_temp, arm_path, MOVEFILE_REPLACE_EXISTING);
}

static LONG CALLBACK handler(EXCEPTION_POINTERS *info)
{
    const EXCEPTION_RECORD *rec = info->ExceptionRecord;
    unsigned char *addr = (unsigned char *)rec->ExceptionInformation[1];
    DWORD i;

    if (rec->ExceptionCode != EXCEPTION_ACCESS_VIOLATION && rec->ExceptionCode != EXCEPTION_IN_PAGE_ERROR)
        return EXCEPTION_CONTINUE_SEARCH;
    if (rec->NumberParameters < 2 || addr < window || addr >= window + WINDOW) return EXCEPTION_CONTINUE_SEARCH;
    seen++;
    seen_code = rec->ExceptionCode;
    seen_params = rec->NumberParameters;
    for (i = 0; i < 3; i++) seen_info[i] = i < rec->NumberParameters ? rec->ExceptionInformation[i] : 0;
    /* memory comes back, as when the program frees a reserve */
    arm(NULL, 0);
    if (rec->ExceptionCode == EXCEPTION_ACCESS_VIOLATION &&
        !VirtualAlloc((void *)((ULONG_PTR)addr & ~(ULONG_PTR)(PAGE - 1)), PAGE, MEM_COMMIT, PAGE_READWRITE))
        return EXCEPTION_CONTINUE_SEARCH;
    return EXCEPTION_CONTINUE_EXECUTION;
}

static DWORD WINAPI watchdog(void *arg)
{
    (void)arg;
    Sleep(60000);
    printf("commit-no-memory step %s did not finish: the fault ran again and again\n", step);
    printf("commit-no-memory verdict=fail\n");
    fflush(stdout);
    ExitProcess(3);
    return 0;
}

static int check(const char *what, int ok)
{
    printf("commit-no-memory %s: %s\n", what, ok ? "ok" : "FAILED");
    return ok;
}

static int state_is(void *addr, DWORD state, DWORD protect, SIZE_T size)
{
    MEMORY_BASIC_INFORMATION info;

    if (!VirtualQuery(addr, &info, sizeof(info))) return 0;
    printf("commit-no-memory   %p state %#lx protect %#lx size %#lx\n", addr, info.State, info.Protect,
           (unsigned long)info.RegionSize);
    return info.State == state && (!protect || info.Protect == protect) && (!size || info.RegionSize == size);
}

/* A commit the host cannot back fails with ERROR_NOT_ENOUGH_MEMORY and leaves
 * the pages reserved: touching one is an access violation the program sees. */
static int commit_fails(void)
{
    unsigned char *base = window;
    volatile unsigned char *bytes = base;
    unsigned char value;
    DWORD error;
    void *got;
    int ok;

    step = "commit";
    ok = arm(base, REGION);
    got = VirtualAlloc(base, REGION, MEM_COMMIT, PAGE_READWRITE);
    error = GetLastError();
    printf("commit-no-memory commit returned %p, error %lu\n", got, error);
    ok = check("commit fails with ERROR_NOT_ENOUGH_MEMORY", ok && !got && error == ERROR_NOT_ENOUGH_MEMORY) && ok;
    ok = check("pages stay reserved", state_is(base, MEM_RESERVE, 0, 0)) && ok;

    step = "touch";
    seen = 0;
    value = bytes[5];
    ok = check("touching a page then is an access violation",
               seen == 1 && seen_code == EXCEPTION_ACCESS_VIOLATION && value == 0) && ok;

    /* The first page is committed now (by the handler): a commit over it and the
     * reserved pages after it fails and leaves each as it was. */
    step = "commit over a committed page";
    bytes[0] = 0x5a;
    ok = arm(base, REGION) && ok;
    got = VirtualAlloc(base, REGION, MEM_COMMIT, PAGE_READWRITE);
    error = GetLastError();
    ok = check("commit over a committed page fails", !got && error == ERROR_NOT_ENOUGH_MEMORY) && ok;
    ok = check("committed page keeps its state", state_is(base, MEM_COMMIT, PAGE_READWRITE, PAGE)) && ok;
    ok = check("next page stays reserved", state_is(base + PAGE, MEM_RESERVE, 0, 0)) && ok;
    seen = 0;
    ok = check("committed page keeps its contents", bytes[0] == 0x5a && seen == 0) && ok;
    return arm(NULL, 0) && ok;
}

/* A protection the host cannot give fails and leaves the old one. */
static int protect_fails(void)
{
    unsigned char *page = window + REGION;
    DWORD old, error;
    BOOL done;
    int ok;

    step = "protect";
    ok = VirtualAlloc(page, PAGE, MEM_COMMIT, PAGE_NOACCESS) == page && arm(page, PAGE);
    done = VirtualProtect(page, PAGE, PAGE_READWRITE, &old);
    error = GetLastError();
    ok = check("protect fails with ERROR_NOT_ENOUGH_MEMORY", ok && !done && error == ERROR_NOT_ENOUGH_MEMORY) && ok;
    ok = check("page keeps PAGE_NOACCESS", state_is(page, MEM_COMMIT, PAGE_NOACCESS, 0)) && ok;
    return arm(NULL, 0) && ok;
}

/* A placeholder that cannot be replaced by committed memory stays a placeholder. */
static int placeholder_stays(void)
{
    virtual_alloc2_fn alloc2 = (virtual_alloc2_fn)(void *)GetProcAddress(GetModuleHandleA("kernelbase.dll"), "VirtualAlloc2");
    unsigned char *base = window + 0x200000;
    DWORD error;
    void *got;
    int ok;

    step = "placeholder";
    if (!alloc2) return check("VirtualAlloc2 exists", 0);
    ok = arm(base, REGION);
    got = alloc2(GetCurrentProcess(), base, REGION, MEM_RESERVE | MEM_COMMIT | MEM_REPLACE_PLACEHOLDER,
                 PAGE_READWRITE, NULL, 0);
    error = GetLastError();
    printf("commit-no-memory replace returned %p, error %lu\n", got, error);
    ok = check("replacing the placeholder fails", !got && error == ERROR_NOT_ENOUGH_MEMORY) && ok;
    ok = arm(NULL, 0) && ok;
    got = alloc2(GetCurrentProcess(), base, REGION, MEM_RESERVE | MEM_COMMIT | MEM_REPLACE_PLACEHOLDER,
                 PAGE_READWRITE, NULL, 0);
    ok = check("the placeholder can be replaced afterwards", got == base) && ok;
    if (got == base) ((volatile unsigned char *)base)[REGION - 1] = 1;
    return ok;
}

/* A write to a write-watched page whose host page cannot be made writable is
 * raised as STATUS_IN_PAGE_ERROR with STATUS_NO_MEMORY, once; after the
 * handler frees memory the write goes through and is watched. */
static int write_watch_raises(void)
{
    unsigned char *base = window + 0x100000;
    void *written[16];
    ULONG_PTR count = ARRAYSIZE(written);
    DWORD granularity;
    int ok;

    step = "write watch";
    ok = VirtualAlloc(base, REGION, MEM_COMMIT, PAGE_READWRITE) == base && arm(base, REGION);
    if (!ok) return check("committing the write-watch region", 0);
    seen = 0;
    ((volatile unsigned char *)base)[100] = 7;
    printf("commit-no-memory write watch: %ld exception(s), code %#lx, %lu parameters, %#lx %p %#lx\n",
           seen, seen_code, seen_params, (unsigned long)seen_info[0], (void *)seen_info[1],
           (unsigned long)seen_info[2]);
    ok = check("the write is raised as STATUS_IN_PAGE_ERROR (STATUS_NO_MEMORY)",
               seen == 1 && seen_code == EXCEPTION_IN_PAGE_ERROR && seen_params == 3 && seen_info[0] == 1 &&
               seen_info[1] == (ULONG_PTR)(base + 100) && (DWORD)seen_info[2] == NO_MEMORY) && ok;
    ok = check("the write went through afterwards", base[100] == 7) && ok;
    ok = check("the write is watched",
               !GetWriteWatch(0, base, REGION, written, &count, &granularity) && count >= 1 && written[0] == base) && ok;
    return arm(NULL, 0) && ok;
}

/* With 16 KiB host pages a write-watched page beside a read-only one takes a
 * host page that stays read-only once the watch ends: the write is stepped
 * over (0974), not taken as resolved forever. Nothing is armed here. */
static int write_watch_beside_read_only(void)
{
    unsigned char *base = window + 0x300000;
    volatile unsigned char *bytes = base;
    DWORD old;
    int ok;

    step = "write watch beside a read-only page";
    ok = VirtualAlloc(base, REGION, MEM_COMMIT, PAGE_READWRITE) == base;
    ok = ok && VirtualProtect(base + PAGE, PAGE, PAGE_READONLY, &old);
    if (!ok) return check("committing the write-watch region", 0);
    seen = 0;
    bytes[0] = 1;
    bytes[2 * PAGE] = 2;
    return check("writes beside a read-only page go through unseen",
                 ok && bytes[0] == 1 && bytes[2 * PAGE] == 2 && seen == 0);
}

/* Reserves the regions the steps use in a window of free addresses: found by
 * reserving the whole window and giving it back, then taken again at once,
 * before another allocation (a thread's stack) can land there. */
static int reserve_regions(void)
{
    virtual_alloc2_fn alloc2 = (virtual_alloc2_fn)(void *)GetProcAddress(GetModuleHandleA("kernelbase.dll"), "VirtualAlloc2");
    void *got[4];
    int i, ok;

    window = VirtualAlloc(NULL, WINDOW, MEM_RESERVE, PAGE_NOACCESS);
    if (!window || !VirtualFree(window, 0, MEM_RELEASE)) return check("finding a window", 0);
    got[0] = VirtualAlloc(window, 0x100000, MEM_RESERVE, PAGE_READWRITE);
    got[1] = VirtualAlloc(window + 0x100000, REGION, MEM_RESERVE | MEM_WRITE_WATCH, PAGE_READWRITE);
    got[2] = alloc2 ? alloc2(GetCurrentProcess(), window + 0x200000, REGION, MEM_RESERVE | MEM_RESERVE_PLACEHOLDER,
                             PAGE_NOACCESS, NULL, 0) : NULL;
    got[3] = VirtualAlloc(window + 0x300000, REGION, MEM_RESERVE | MEM_WRITE_WATCH, PAGE_READWRITE);
    printf("commit-no-memory window %p regions %p %p %p %p\n", window, got[0], got[1], got[2], got[3]);
    for (i = 0, ok = 1; i < 4; i++) ok = ok && got[i] == window + i * 0x100000;
    return check("reserving the regions", ok);
}

int main(int argc, char **argv)
{
    int ok;

    if (argc < 2)
    {
        printf("usage: %s WINDOW-FILE\n", argv[0]);
        return 2;
    }
    arm_path = argv[1];
    snprintf(arm_temp, sizeof(arm_temp), "%s.tmp", arm_path);
    setvbuf(stdout, NULL, _IONBF, 0);
    ok = AddVectoredExceptionHandler(1, handler) && CreateThread(NULL, 0, watchdog, NULL, 0, NULL) &&
         reserve_regions();
    if (ok)
    {
        ok = commit_fails();
        ok = protect_fails() && ok;
        ok = placeholder_stays() && ok;
        ok = write_watch_raises() && ok;
        ok = write_watch_beside_read_only() && ok;
    }
    arm(NULL, 0);
    printf("commit-no-memory verdict=%s\n", ok ? "pass" : "fail");
    fflush(stdout);
    return ok ? 0 : 1;
}
