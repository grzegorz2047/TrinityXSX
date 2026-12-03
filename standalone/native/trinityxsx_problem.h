/* SPDX-License-Identifier: MIT */
/* Plain-language explanations of TrinityXSX startup failures, shared by eboot.bin (launcher.c)
 * and pw_runner.bin (the prospero-win runner). A failure that sends the user back to the PS5 home
 * screen shows a PS5 notification and leaves <root>/TRINITYXSX-PROBLEM.txt, so the user can see
 * what went wrong and what to try without reading startup.log. The library removes the file once
 * its window opens. See docs/TROUBLESHOOTING.md. */
#ifndef TRINITYXSX_PROBLEM_H
#define TRINITYXSX_PROBLEM_H

#include <stddef.h>

#define TRINITYXSX_PROBLEM_FILE "TRINITYXSX-PROBLEM.txt"

/* What a failure means for the user. All strings are static, plain English. */
struct trinityxsx_problem {
    const char *notice; /* one short sentence for the PS5 notification */
    const char *what;   /* what happened */
    const char *why;    /* why this usually happens */
    const char *steps;  /* numbered steps, one per line */
};

/* The explanation of a failure at `stage` (the startup.log stage name) with `code` (an errno or
 * the stage's own detail). Never fails: unknown stages get a general explanation. */
void trinityxsx_problem_lookup(const char *stage, int code, struct trinityxsx_problem *out);

/* The text of TRINITYXSX-PROBLEM.txt. Returns its length, or -1 when `size` is too small. */
int trinityxsx_problem_format(const char *stage, int code, const char *version, char *buf, size_t size);

/* The notification text: the notice, plus where the file is when `with_file` is set. */
int trinityxsx_problem_notice(const char *stage, int code, int with_file, char *buf, size_t size);

/* Show the notification and, when `root` is not NULL, write <root>/TRINITYXSX-PROBLEM.txt.
 * Only the first report of a process is shown and written: the first failure is the cause, the
 * ones after it are its effects. Returns 1 when the file was written, 0 otherwise. */
int trinityxsx_problem_report(const char *root, const char *stage, int code);

/* Show a PS5 notification that is not a failure, e.g. that a start takes longer. Returns 0, or
 * what the PS5 answered when it refused. Leaves errno alone. */
int trinityxsx_notice(const char *text);

#endif
