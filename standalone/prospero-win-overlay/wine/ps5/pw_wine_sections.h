/* SPDX-License-Identifier: LGPL-2.1-or-later */
#ifndef PW_WINE_SECTIONS_H
#define PW_WINE_SECTIONS_H
#include "pw_wine_dmem.h"

/* Anonymous sections backed by the console's direct memory.
 *
 * An anonymous section is a shared memory object (patch 0730), and what it
 * holds counts against the title's 440 MiB of flexible memory. An emulator's
 * guest memory is one section with several views: 512 MiB and more for an
 * Xbox 360. Direct memory can be mapped at several addresses at once, so for
 * a section that asks for it (pw_wine_section_abi.h) the shared memory object
 * is only its name, and its pages are direct memory.
 *
 * A section takes direct memory in chunks, when a page of theirs is first
 * committed: at once where a view maps it, or, for one created with
 * SEC_RESERVE, when a view commits the page. Such a page then appears in all
 * views, as a page of a section does. It stays until the section is closed
 * and its last view is gone.
 *
 * The caller owns the views' address space: it reserves the range before
 * pw_wine_sections_map and takes it back after pw_wine_sections_unmap. As in
 * pw_wine_dmem the kernel is reached only through the operations, every entry
 * point takes the lock, and none allocates from a heap. */

enum {
    PW_WINE_SECTION_CHUNK = 0x100000,
    PW_WINE_SECTIONS_MAX = 16,
};

typedef struct PwWineSection {
    uint64_t id;              /* 0: free */
    size_t bytes;
    unsigned lazy;            /* SEC_RESERVE */
    unsigned views;
    const volatile uint32_t *closed;  /* set by its owner */
    void *table;              /* pw_wine_sections_table_bytes() */
    int64_t *chunks;          /* direct memory of each chunk, or -1 */
    uint8_t *committed;       /* a bit for each page */
} PwWineSection;

typedef struct PwWineSectionView {
    uintptr_t address;
    size_t bytes, offset;
    uint16_t section;
    uint16_t protection;      /* of pages committed through another view */
} PwWineSectionView;

typedef struct PwWineSections {
    PwWineDmemOps ops;
    /* Give back a table that pw_wine_sections_open took, and `closed`. */
    void (*drop)(void *context, void *table, size_t bytes, const volatile uint32_t *closed);
    int lock;
    PwWineSection sections[PW_WINE_SECTIONS_MAX];
    PwWineSectionView *views; /* sorted by address, never overlapping */
    uint32_t view_count, view_capacity;
    uint64_t backed_bytes;
} PwWineSections;

int pw_wine_sections_init(PwWineSections *, const PwWineDmemOps *, PwWineSectionView *views, uint32_t capacity,
                          void (*drop)(void *, void *, size_t, const volatile uint32_t *));
/* What pw_wine_sections_open needs as `table`, zeroed. */
size_t pw_wine_sections_table_bytes(const PwWineSections *, size_t bytes);
/* The section with this id, or -1. */
int pw_wine_sections_find(PwWineSections *, uint64_t id);
/* Its number, or -1 when there are too many. Closed ones without a view go
 * first. */
int pw_wine_sections_open(PwWineSections *, uint64_t id, size_t bytes, unsigned lazy,
                          const volatile uint32_t *closed, void *table);
/* A view over a reserved range. 0, or -1 with the range unchanged but for
 * what was mapped into it, and no view. */
int pw_wine_sections_map(PwWineSections *, int section, uintptr_t address, size_t bytes, size_t offset,
                         unsigned protection);
/* The range is about to be something else. */
void pw_wine_sections_unmap(PwWineSections *, uintptr_t address, size_t bytes);
/* 1 when address is in a view; *piece is how far that holds, at most bytes. */
int pw_wine_sections_split(PwWineSections *, uintptr_t address, size_t bytes, size_t *piece);
/* mprotect in a view. Pages that become accessible are committed. */
int pw_wine_sections_protect(PwWineSections *, uintptr_t address, size_t bytes, unsigned protection);
/* 1 when the view at address is of a lazy section: this is the protection of
 * what other views commit from now on, and of what is committed already. */
int pw_wine_sections_view_protection(PwWineSections *, uintptr_t address, unsigned protection);
uint64_t pw_wine_sections_backed(PwWineSections *);

#endif
