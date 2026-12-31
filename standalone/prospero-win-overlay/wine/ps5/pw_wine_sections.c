/* SPDX-License-Identifier: LGPL-2.1-or-later */
/* Anonymous sections in direct memory; see pw_wine_sections.h. */
#include "pw_wine_sections.h"
#include <string.h>

enum { CHUNK = PW_WINE_SECTION_CHUNK, READ_WRITE = PW_WINE_DMEM_READ | PW_WINE_DMEM_WRITE };

static void lock(PwWineSections *s)
{
    while (__atomic_exchange_n(&s->lock, 1, __ATOMIC_ACQUIRE)) __builtin_ia32_pause();
}
static void unlock(PwWineSections *s) { __atomic_store_n(&s->lock, 0, __ATOMIC_RELEASE); }

static size_t chunks_of(size_t bytes) { return (bytes + CHUNK - 1) / CHUNK; }
static size_t pages_of(const PwWineSections *s, size_t bytes) { return (bytes + s->ops.page - 1) / s->ops.page; }
static uintptr_t end_of(const PwWineSectionView *view) { return view->address + view->bytes; }

static int is_committed(const PwWineSection *section, size_t page)
{
    return section->committed[page / 8] >> (page % 8) & 1;
}

/* The first view that ends after address. */
static uint32_t first_after(const PwWineSections *s, uintptr_t address)
{
    uint32_t low = 0, high = s->view_count;
    while (low < high) {
        const uint32_t mid = low + (high - low) / 2;
        if (end_of(&s->views[mid]) > address) high = mid;
        else low = mid + 1;
    }
    return low;
}

static void insert_view(PwWineSections *s, uint32_t at, PwWineSectionView view)
{
    memmove(&s->views[at + 1], &s->views[at], (s->view_count - at) * sizeof(*s->views));
    s->views[at] = view;
    s->view_count++;
    s->sections[view.section].views++;
}

static void remove_view(PwWineSections *s, uint32_t at)
{
    s->sections[s->views[at].section].views--;
    memmove(&s->views[at], &s->views[at + 1], (s->view_count - at - 1) * sizeof(*s->views));
    s->view_count--;
}

/* Closed sections without a view give back what they had. */
static void sweep(PwWineSections *s)
{
    for (unsigned i = 0; i < PW_WINE_SECTIONS_MAX; i++) {
        PwWineSection *section = &s->sections[i];
        if (!section->id || section->views || !__atomic_load_n(section->closed, __ATOMIC_ACQUIRE)) continue;
        for (size_t n = 0; n < chunks_of(section->bytes); n++) {
            if (section->chunks[n] < 0) continue;
            (void)s->ops.release(s->ops.context, section->chunks[n], CHUNK);
            s->backed_bytes -= CHUNK;
        }
        s->drop(s->ops.context, section->table, pw_wine_sections_table_bytes(s, section->bytes), section->closed);
        memset(section, 0, sizeof(*section));
    }
}

/* Direct memory for the chunks [first, last), in as few pieces as there are. */
static int take_chunks(PwWineSections *s, PwWineSection *section, size_t first, size_t last)
{
    while (first < last) {
        size_t count = 0;
        int64_t offset;

        if (section->chunks[first] >= 0) {
            first++;
            continue;
        }
        while (first + count < last && section->chunks[first + count] < 0) count++;
        while (s->ops.allocate(s->ops.context, count * CHUNK, &offset)) {
            if (count == 1) return -1;
            count /= 2;
        }
        if (s->ops.clear(s->ops.context, count * CHUNK, offset)) {
            (void)s->ops.release(s->ops.context, offset, count * CHUNK);
            return -1;
        }
        for (size_t n = 0; n < count; n++) section->chunks[first + n] = offset + (int64_t)(n * CHUNK);
        s->backed_bytes += count * CHUNK;
        first += count;
    }
    return 0;
}

static int64_t physical(const PwWineSections *s, const PwWineSection *section, size_t page)
{
    const size_t at = page * s->ops.page;
    return section->chunks[at / CHUNK] + (int64_t)(at % CHUNK);
}

/* The committed pages of [first, last) where a view has them. */
static int map_pages(PwWineSections *s, const PwWineSectionView *view, size_t first, size_t last, unsigned protection)
{
    const PwWineSection *section = &s->sections[view->section];
    const size_t page = s->ops.page;
    const size_t low = view->offset / page, high = low + view->bytes / page;

    if (first < low) first = low;
    if (last > high) last = high;
    while (first < last) {
        size_t count = 1;
        unsigned mapped = protection == PW_WINE_DMEM_READ ? PW_WINE_DMEM_READ : READ_WRITE;
        const uintptr_t to = view->address + (first - low) * page;

        if (!is_committed(section, first)) {
            first++;
            continue;
        }
        while (first + count < last && is_committed(section, first + count) &&
               physical(s, section, first + count) == physical(s, section, first) + (int64_t)(count * page))
            count++;
        if (s->ops.map(s->ops.context, to, count * page, physical(s, section, first), &mapped)) return -1;
        if (mapped != protection && s->ops.protect(s->ops.context, to, count * page, protection)) return -1;
        first += count;
    }
    return 0;
}

/* Pages [first, last) of a section from now on, in all its views. */
static int commit(PwWineSections *s, unsigned number, size_t first, size_t last)
{
    PwWineSection *section = &s->sections[number];
    const size_t page = s->ops.page;
    int status = 0;

    while (first < last && !status) {
        size_t end = first;

        if (is_committed(section, first)) {
            first++;
            continue;
        }
        while (end < last && !is_committed(section, end)) end++;
        if (take_chunks(s, section, first * page / CHUNK, chunks_of(end * page))) return -1;
        for (size_t n = first; n < end; n++) section->committed[n / 8] |= (uint8_t)(1u << (n % 8));
        for (uint32_t i = 0; i < s->view_count; i++)
            if (s->views[i].section == number && map_pages(s, &s->views[i], first, end, s->views[i].protection))
                status = -1;
        first = end;
    }
    return status;
}

int pw_wine_sections_init(PwWineSections *s, const PwWineDmemOps *ops, PwWineSectionView *views, uint32_t capacity,
                          void (*drop)(void *, void *, size_t, const volatile uint32_t *))
{
    if (!s || !ops || !views || !capacity || !drop || !ops->page || CHUNK % ops->page) return -1;
    memset(s, 0, sizeof(*s));
    s->ops = *ops;
    s->views = views;
    s->view_capacity = capacity;
    s->drop = drop;
    return 0;
}

size_t pw_wine_sections_table_bytes(const PwWineSections *s, size_t bytes)
{
    return chunks_of(bytes) * sizeof(int64_t) + (pages_of(s, bytes) + 7) / 8;
}

int pw_wine_sections_find(PwWineSections *s, uint64_t id)
{
    int found = -1;

    lock(s);
    for (int i = 0; id && i < PW_WINE_SECTIONS_MAX; i++)
        if (s->sections[i].id == id) found = i;
    unlock(s);
    return found;
}

int pw_wine_sections_open(PwWineSections *s, uint64_t id, size_t bytes, unsigned lazy,
                          const volatile uint32_t *closed, void *table)
{
    int number = -1;

    lock(s);
    sweep(s);
    for (int i = 0; id && bytes && number < 0 && i < PW_WINE_SECTIONS_MAX; i++)
        if (!s->sections[i].id) number = i;
    if (number >= 0) {
        PwWineSection *section = &s->sections[number];
        const size_t chunks = chunks_of(bytes);

        *section = (PwWineSection){ .id = id, .bytes = bytes, .lazy = !!lazy, .closed = closed, .table = table,
                                    .chunks = table, .committed = (uint8_t *)table + chunks * sizeof(int64_t) };
        for (size_t n = 0; n < chunks; n++) section->chunks[n] = -1;
    }
    unlock(s);
    return number;
}

/* The views' part in [address, +bytes) is gone; one entry may be needed. */
static void cut(PwWineSections *s, uintptr_t address, size_t bytes)
{
    const uintptr_t end = address + bytes;

    for (uint32_t i = first_after(s, address); i < s->view_count && s->views[i].address < end;) {
        PwWineSectionView *view = &s->views[i];
        PwWineSectionView right = *view;
        const int keep_left = view->address < address, keep_right = end_of(view) > end;

        right.address = end;
        right.bytes = end_of(view) - end;
        right.offset += end - view->address;
        if (keep_left) {
            view->bytes = address - view->address;
            if (keep_right) insert_view(s, i + 1, right);
        } else if (keep_right) {
            *view = right;
        } else {
            remove_view(s, i);
            continue;
        }
        i++;
    }
}

int pw_wine_sections_map(PwWineSections *s, int number, uintptr_t address, size_t bytes, size_t offset,
                         unsigned protection)
{
    const size_t page = s->ops.page;
    int status = -1;

    lock(s);
    if (number >= 0 && number < PW_WINE_SECTIONS_MAX && s->sections[number].id && bytes &&
        !((address | bytes | offset) % page) && s->view_count + 2 <= s->view_capacity) {
        const PwWineSection *section = &s->sections[number];
        const size_t all = pages_of(s, section->bytes), first = offset / page, last = first + bytes / page;

        if (last <= all) {
            const PwWineSectionView view = { address, bytes, offset, (uint16_t)number, (uint16_t)(protection & 7) };

            cut(s, address, bytes);
            insert_view(s, first_after(s, address), view);
            status = map_pages(s, &view, first, last, view.protection);
            if (!status && !section->lazy) status = commit(s, (unsigned)number, first, last);
            if (status) cut(s, address, bytes);
        }
    }
    unlock(s);
    return status;
}

void pw_wine_sections_unmap(PwWineSections *s, uintptr_t address, size_t bytes)
{
    lock(s);
    if (s->view_count && s->view_count < s->view_capacity) {
        const uint32_t before = s->view_count;
        cut(s, address, bytes);
        if (s->view_count < before) sweep(s);
    }
    unlock(s);
}

int pw_wine_sections_split(PwWineSections *s, uintptr_t address, size_t bytes, size_t *piece)
{
    uintptr_t end = address + bytes < address ? UINTPTR_MAX : address + bytes;
    int inside = 0;

    lock(s);
    const uint32_t i = first_after(s, address);
    if (i < s->view_count) {
        inside = s->views[i].address <= address;
        const uintptr_t edge = inside ? end_of(&s->views[i]) : s->views[i].address;
        if (edge < end) end = edge;
    }
    unlock(s);
    *piece = end - address;
    return inside;
}

/* Committed pages of [first, last) of a view, with a new protection. */
static int protect_pages(PwWineSections *s, const PwWineSectionView *view, size_t first, size_t last,
                         unsigned protection)
{
    const PwWineSection *section = &s->sections[view->section];
    const size_t page = s->ops.page, low = view->offset / page;

    while (first < last) {
        size_t count = 0;

        while (first + count < last && is_committed(section, first + count)) count++;
        if (count && s->ops.protect(s->ops.context, view->address + (first - low) * page, count * page, protection))
            return -1;
        first += count ? count : 1;
    }
    return 0;
}

int pw_wine_sections_protect(PwWineSections *s, uintptr_t address, size_t bytes, unsigned protection)
{
    const uintptr_t end = address + bytes;
    const size_t page = s->ops.page;
    int status = 0;

    protection &= 7;
    lock(s);
    for (uint32_t i = first_after(s, address); !status && i < s->view_count && s->views[i].address < end; i++) {
        const PwWineSectionView *view = &s->views[i];
        const uintptr_t from = view->address > address ? view->address : address;
        const uintptr_t to = end_of(view) < end ? end_of(view) : end;
        const size_t first = (view->offset + (from - view->address)) / page, last = first + (to - from) / page;

        if (protection) status = commit(s, view->section, first, last);
        if (!status) status = protect_pages(s, view, first, last, protection);
    }
    unlock(s);
    return status;
}

int pw_wine_sections_view_protection(PwWineSections *s, uintptr_t address, unsigned protection)
{
    int lazy = 0;

    lock(s);
    const uint32_t i = first_after(s, address);
    if (i < s->view_count && s->views[i].address <= address && s->sections[s->views[i].section].lazy) {
        PwWineSectionView *view = &s->views[i];
        const size_t first = view->offset / s->ops.page;

        lazy = 1;
        view->protection = (uint16_t)(protection & 7);
        (void)protect_pages(s, view, first, first + view->bytes / s->ops.page, view->protection);
    }
    unlock(s);
    return lazy;
}

uint64_t pw_wine_sections_backed(PwWineSections *s)
{
    uint64_t bytes;

    lock(s);
    bytes = s->backed_bytes;
    unlock(s);
    return bytes;
}
