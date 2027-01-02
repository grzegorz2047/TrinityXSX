/* SPDX-License-Identifier: MIT
 * Single-shot TrinityXSX test starter for the homebrew SDK. No resident code.
 * The default build only checks whether the console is idle.
 */
#include <stdint.h>
#include <stdio.h>
#include <string.h>
#include <errno.h>
#include <unistd.h>

#ifndef TRINITY_TEST_START
#define TRINITY_TEST_START 0
#endif
#ifndef TRINITY_REOPEN_MENU
#define TRINITY_REOPEN_MENU 0
#endif
#if TRINITY_TEST_START && TRINITY_REOPEN_MENU
#error Separate the two operations so the host can verify idle state
#endif

typedef struct {
    uint32_t size;
    uint32_t user;
    uint32_t options;
    uint64_t crash_report;
    uint32_t flags;
} LaunchContext;
_Static_assert(sizeof(LaunchContext) == 32, "System service launch ABI");

extern int sceSystemServiceGetAppIdOfRunningBigApp(void);
extern int sceSystemServiceGetAppTitleId(int, char *);
extern int sceUserServiceInitialize(void *);
extern int sceUserServiceGetForegroundUser(uint32_t *);
extern void sceUserServiceTerminate(void);
extern int sceSystemServiceLaunchApp(const char *, char **, LaunchContext *);
#if TRINITY_REOPEN_MENU
extern int sceSystemServiceKillApp(int, int, int, int);
#define ROOT "/data/homebrew/PPSA83601/"

/* The host has verified the ticket, an idle Web Companion twice, and the
 * storage ring. Re-check the storage root and exact application at handoff.
 * The native service takes the single app instance id. Never close another
 * title or retry a close on timeout. */
static int restart_menu(int app) {
    if (access(ROOT "bench/request.toml", R_OK) != 0 ||
        access(ROOT "active_launch.txt", F_OK) == 0 || errno != ENOENT ||
        access(ROOT "restart.flag", F_OK) == 0 || errno != ENOENT ||
        access(ROOT "restart_game.flag", F_OK) == 0 || errno != ENOENT ||
        app != sceSystemServiceGetAppIdOfRunningBigApp()) {
        puts("TRINITY CHANGED");
        return 2;
    }
    int status = sceSystemServiceKillApp(app, -1, 0, 0);
    if (status != 0) {
        printf("TRINITY REFUSED %08x\n", (unsigned)status);
        return 3;
    }
    puts("TRINITY REOPEN");
    return 0;
}
#endif

static int check_idle(int *instance) {
    int app = sceSystemServiceGetAppIdOfRunningBigApp();
    if (app > 0) {
        char title[64] = {0};
        int rc = sceSystemServiceGetAppTitleId(app, title);
        if (rc != 0 || !title[0]) {
            printf("TRINITY UNIDENTIFIED %08x\n", (unsigned)rc);
        } else {
            if (!memcmp(title, "PPSA83601", 10)) {
                *instance = app;
                if (!TRINITY_REOPEN_MENU) puts("TRINITY RUNNING");
            } else {
                puts("TRINITY BUSY");
            }
        }
        return 0;
    }
    if (app != 0 && app != -1) {
        printf("TRINITY UNKNOWN %08x\n", (unsigned)app);
        return 0;
    }
    return 1;
}

static int run(void) {
    LaunchContext context = {0};
    int error = sceUserServiceGetForegroundUser(&context.user);
    if (error || context.user == UINT32_MAX) {
        puts("TRINITY NO_USER");
        return 1;
    }
    int instance = 0;
    if (!check_idle(&instance)) {
#if TRINITY_REOPEN_MENU
        if (instance > 0) return restart_menu(instance);
#endif
        return 2;
    }
#if TRINITY_TEST_START
    char *args[] = { NULL };
    int result = sceSystemServiceLaunchApp("PPSA83601", args, &context);
    if (result < 0) {
        printf("TRINITY REFUSED %08x\n", (unsigned)result);
        return 3;
    }
    puts("TRINITY ACCEPTED");
#else
    puts("TRINITY READY");
#endif
    return 0;
}

int main(void) {
    int error = sceUserServiceInitialize(NULL);
    if (error) {
        printf("TRINITY INIT_FAILED %08x\n", (unsigned)error);
        return 4;
    }
    int result = run();
    fflush(stdout);
    sceUserServiceTerminate();
    return result;
}
