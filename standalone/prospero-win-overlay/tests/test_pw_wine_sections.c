/* SPDX-License-Identifier: LGPL-2.1-or-later */
/* pw_wine_sections against a model of the console's memory: which page of
 * direct memory each address shows, and with what protection. */
#include "../wine/ps5/pw_wine_sections.h"
#include <assert.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

enum { PAGE = 0x4000, PER_CHUNK = PW_WINE_SECTION_CHUNK / PAGE, SPACE = 2048, PHYS = 1024, VIEWS = 16 };
#define BASE ((uintptr_t)0x10000000)

static int shown[SPACE];          /* page of direct memory, or -1 */
static unsigned prot[SPACE];
static unsigned char taken[PHYS], cleared[PHYS];
static unsigned limit, drops;     /* pages that may be taken in all */
static int refuse_map;

static size_t at(uintptr_t a) { assert(a >= BASE && !((a - BASE) % PAGE)); return (a - BASE) / PAGE; }
static unsigned used(void) { unsigned n = 0; for (int i = 0; i < PHYS; i++) n += taken[i]; return n; }

static int reserve(void *c, uintptr_t a, size_t b) { (void)c; (void)a; (void)b; return 0; }
static int allocate(void *c, size_t bytes, int64_t *offset)
{
    const unsigned n = (unsigned)(bytes / PAGE);
    (void)c;
    if (used() + n > limit) return -1;
    for (unsigned p = 0, run = 0; p < PHYS; p++) {
        run = taken[p] ? 0 : run + 1;
        if (run < n) continue;
        memset(&taken[p + 1 - n], 1, n);
        memset(&cleared[p + 1 - n], 0, n);
        *offset = (int64_t)(p + 1 - n) * PAGE;
        return 0;
    }
    return -1;
}
static int clear(void *c, size_t bytes, int64_t offset)
{
    (void)c;
    memset(&cleared[offset / PAGE], 1, bytes / PAGE);
    return 0;
}
static int map(void *c, uintptr_t a, size_t bytes, int64_t offset, unsigned *p)
{
    (void)c;
    if (refuse_map) return -1;
    for (size_t i = 0; i < bytes / PAGE; i++) {
        assert(taken[offset / PAGE + (int64_t)i] && cleared[offset / PAGE + (int64_t)i]);
        shown[at(a) + i] = (int)(offset / PAGE + (int64_t)i);
        prot[at(a) + i] = *p;
    }
    return 0;
}
static int protect(void *c, uintptr_t a, size_t bytes, unsigned p)
{
    (void)c;
    for (size_t i = 0; i < bytes / PAGE; i++) {
        assert(shown[at(a) + i] >= 0);     /* never of a page that is not there */
        prot[at(a) + i] = p;
    }
    return 0;
}
static int unmap(void *c, uintptr_t a, size_t bytes) { (void)c; (void)a; (void)bytes; return 0; }
static int release(void *c, int64_t offset, size_t bytes)
{
    (void)c;
    for (size_t i = 0; i < bytes / PAGE; i++) {
        assert(taken[offset / PAGE + (int64_t)i]);
        taken[offset / PAGE + (int64_t)i] = 0;
    }
    return 0;
}
static void drop(void *c, void *table, size_t bytes, const volatile uint32_t *closed)
{
    (void)c; (void)bytes;
    assert(*closed);
    free(table);
    drops++;
}

static PwWineSections s;
static PwWineSectionView views[VIEWS];
static const PwWineDmemOps ops = { NULL, PAGE, reserve, allocate, clear, map, protect, unmap, release };

static void start(void)
{
    for (int i = 0; i < SPACE; i++) shown[i] = -1;
    memset(prot, 0, sizeof(prot));
    memset(taken, 0, sizeof(taken));
    limit = PHYS;
    drops = 0;
    assert(!pw_wine_sections_init(&s, &ops, views, VIEWS, drop));
}
/* What the caller does with a range that is no view any more. */
static void gone(size_t first, size_t count)
{
    pw_wine_sections_unmap(&s, BASE + first * PAGE, count * PAGE);
    for (size_t i = first; i < first + count; i++) shown[i] = -1, prot[i] = 0;
}
static int open_section(uint64_t id, size_t pages, unsigned lazy, const volatile uint32_t *closed)
{
    return pw_wine_sections_open(&s, id, pages * PAGE, lazy, closed,
                                 calloc(1, pw_wine_sections_table_bytes(&s, pages * PAGE)));
}
static int view(int n, size_t first, size_t pages, size_t offset, unsigned p)
{
    return pw_wine_sections_map(&s, n, BASE + first * PAGE, pages * PAGE, offset * PAGE, p);
}
static int guard(size_t first, size_t pages, unsigned p)
{
    return pw_wine_sections_protect(&s, BASE + first * PAGE, pages * PAGE, p);
}

static void test_committed(void)
{
    volatile uint32_t closed = 0;
    int n;

    start();
    n = open_section(7, 3 * PER_CHUNK, 0, &closed);
    assert(n >= 0 && pw_wine_sections_find(&s, 7) == n && pw_wine_sections_find(&s, 8) == -1);
    assert(used() == 0);
    /* A view has all its pages at once, and two views the same ones. */
    assert(!view(n, 0, 10, 0, 3) && used() == PER_CHUNK);
    assert(!view(n, 100, 4, 5, 1));
    for (int i = 0; i < 4; i++) assert(shown[100 + i] == shown[5 + i] && prot[100 + i] == 1 && prot[5 + i] == 3);
    /* Protection is each view's own; none is a protection as well. */
    assert(!guard(6, 1, 0) && prot[6] == 0 && prot[101] == 1);
    assert(!guard(6, 1, 5) && prot[6] == 5 && shown[6] == shown[101]);
    /* Past the end, and unaligned: refused. */
    assert(view(n, 200, 2, 3 * PER_CHUNK - 1, 3) == -1);
    assert(pw_wine_sections_map(&s, n, BASE + 1, PAGE, 0, 3) == -1);
    /* A hole in a view leaves its sides, which still know their pages. */
    gone(3, 2);
    {
        size_t piece;
        assert(pw_wine_sections_split(&s, BASE, 10 * PAGE, &piece) == 1 && piece == 3 * PAGE);
        assert(pw_wine_sections_split(&s, BASE + 3 * PAGE, 7 * PAGE, &piece) == 0 && piece == 2 * PAGE);
        assert(pw_wine_sections_split(&s, BASE + 5 * PAGE, 9 * PAGE, &piece) == 1 && piece == 5 * PAGE);
    }
    assert(!guard(5, 5, 1) && prot[9] == 1);
    /* Closed, and then its last view goes: the memory is given back. */
    closed = 1;
    gone(0, 10);
    assert(used() == PER_CHUNK && !drops);
    gone(100, 4);
    assert(used() == 0 && drops == 1 && pw_wine_sections_backed(&s) == 0 && pw_wine_sections_find(&s, 7) == -1);
}

static void test_lazy(void)
{
    volatile uint32_t closed = 0, other = 1;
    int n;

    start();
    n = open_section(1, 6 * PER_CHUNK, 1, &closed);
    /* Guest memory seen three times, the last in part. */
    assert(!view(n, 0, 4 * PER_CHUNK, 0, 0) && !view(n, 512, 4 * PER_CHUNK, 0, 0) &&
           !view(n, 1024, 8, PER_CHUNK - 4, 0));
    assert(used() == 0);
    assert(pw_wine_sections_view_protection(&s, BASE, 3) == 1);
    assert(pw_wine_sections_view_protection(&s, BASE + 512 * PAGE, 3) == 1);
    assert(pw_wine_sections_view_protection(&s, BASE + 1024 * PAGE, 1) == 1);
    assert(pw_wine_sections_view_protection(&s, BASE + 2000 * PAGE, 3) == 0);
    assert(used() == 0);
    /* No access commits nothing. */
    assert(!guard(0, 100, 0) && used() == 0);
    /* Committed in one view, across two chunks: in all of them. */
    assert(!guard(PER_CHUNK - 2, 4, 3) && used() == 2 * PER_CHUNK);
    for (int i = -2; i < 2; i++) {
        assert(shown[PER_CHUNK + i] >= 0 && shown[512 + PER_CHUNK + i] == shown[PER_CHUNK + i] &&
               shown[1024 + 4 + i] == shown[PER_CHUNK + i]);
        assert(prot[PER_CHUNK + i] == 3 && prot[512 + PER_CHUNK + i] == 3 && prot[1024 + 4 + i] == 1);
    }
    assert(shown[PER_CHUNK - 3] == -1 && shown[512 + PER_CHUNK + 2] == -1);
    /* A commit again, wider: what was there stays, with its contents. */
    {
        const int was = shown[PER_CHUNK];
        assert(!guard(512 + PER_CHUNK - 4, 8, 3) && shown[PER_CHUNK] == was && shown[PER_CHUNK - 4] >= 0);
        assert(used() == 2 * PER_CHUNK);
    }
    /* A view made later shows what is committed. */
    assert(!view(n, 1100, 4, PER_CHUNK - 6, 3));
    assert(shown[1100] == -1 && shown[1101] == -1 && shown[1102] == shown[PER_CHUNK - 4]);
    /* Out of direct memory: the commit fails, and works once there is some. */
    limit = used();
    assert(guard(3 * PER_CHUNK, 1, 3) == -1 && shown[3 * PER_CHUNK] == -1);
    limit = PHYS;
    assert(!guard(3 * PER_CHUNK, 1, 3) && shown[512 + 3 * PER_CHUNK] == shown[3 * PER_CHUNK]);
    /* A closed section without a view goes when another is opened. */
    assert(open_section(2, 10, 0, &other) >= 0 && open_section(3, 10, 0, &closed) >= 0);
    assert(drops == 1 && pw_wine_sections_find(&s, 2) == -1 && pw_wine_sections_find(&s, 1) == n);
}

static void test_limits(void)
{
    volatile uint32_t closed = 0;
    int n;

    start();
    n = open_section(1, PER_CHUNK, 0, &closed);
    refuse_map = 1;
    assert(view(n, 0, 4, 0, 3) == -1 && s.view_count == 0);
    refuse_map = 0;
    for (int i = 0; i < VIEWS - 1; i++) assert(!view(n, (size_t)i * 2, 1, 0, 3));
    assert(view(n, 200, 1, 0, 3) == -1);
    for (uint64_t id = 2; id <= PW_WINE_SECTIONS_MAX; id++) assert(open_section(id, 1, 0, &closed) >= 0);
    assert(pw_wine_sections_open(&s, 99, PAGE, 0, &closed, NULL) == -1);
}

int main(void)
{
    test_committed();
    test_lazy();
    test_limits();
    printf("wine sections passed: views of the same pages, commit in one seen in all, protection by view, "
           "holes, memory given back once closed and unmapped, refusals\n");
    return 0;
}
