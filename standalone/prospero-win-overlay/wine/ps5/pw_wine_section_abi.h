/* SPDX-License-Identifier: LGPL-2.1-or-later */
#ifndef PW_WINE_SECTION_ABI_H
#define PW_WINE_SECTION_ABI_H
#include <stdint.h>

/* How wineserver tells ntdll that an anonymous section wants direct memory
 * (pw_wine_sections.h): its shared memory object is one host page longer than
 * the section, and that page starts with this. The section itself stays
 * usable as shared memory where ntdll cannot do better. Only sections with
 * one of these names are so; nothing changes for any other program. */
#define PW_WINE_SECTION_MAGIC 0x31544345534d4450ull /* "PDMSECT1" */

typedef struct PwWineSectionHeader {
    uint64_t magic;
    uint64_t id;              /* never used twice */
    uint64_t bytes;           /* in whole host pages */
    uint32_t lazy;            /* SEC_RESERVE */
    volatile uint32_t closed; /* no handle is left */
} PwWineSectionHeader;

/* The names of the guest memory and the translated code of Xenia, and what
 * other programs can call theirs. */
#define PW_WINE_SECTION_NAMES { "xenia_memory_", "xenia_code_cache_", "ucl_direct_" }

#endif
