#ifndef PW_PAGE_TABLES_H
#define PW_PAGE_TABLES_H

/* An estimate of the hardware page tables the process's mappings take, from
 * the mappings alone (sceKernelVirtualQuery): the kernel does not say how many
 * it holds. A 2 MiB block of address space takes no page table of its own when
 * one direct-memory mapping covers all of it with a 2 MiB-aligned physical
 * offset (a 2 MiB superpage); any other block that something is mapped in
 * (several mappings, part of one, flexible memory, a physical offset off 2 MiB)
 * takes one. The CPU and the GPU are counted apart: a mapping without GPU
 * access takes none of the GPU's.
 *
 * It can count too few, never too many split blocks: the kernel reports
 * neighbouring mappings of contiguous physical memory as one record, so a
 * block made of 16 KiB maps that the kernel did not promote to a superpage
 * can look whole here.
 *
 * Feed the mappings in address order (pw_page_tables_add), then
 * pw_page_tables_finish. */

#include <stdint.h>
#include <string.h>

enum {
    PW_PAGE_TABLE_BLOCK_SHIFT = 21,
    PW_PAGE_TABLE_PROT_CPU = 0x07, /* read, write, execute */
    PW_PAGE_TABLE_PROT_GPU = 0x30, /* GPU read, GPU write */
    PW_PAGE_TABLE_FLAG_DIRECT = 0x02,
};

#define PW_PAGE_TABLE_RADV_START ((uint64_t)0x4000000000ULL)
#define PW_PAGE_TABLE_RADV_END   ((uint64_t)0x8000000000ULL)

typedef struct {
    uint64_t cpu_only_bytes;      /* direct, CPU-only protection, outside RADV VA window */
    uint64_t cpu_gpu_bytes;       /* direct, CPU+GPU protection, outside RADV VA window */
    uint64_t gpu_only_bytes;      /* direct, GPU-only protection, outside RADV VA window */
    uint64_t noaccess_bytes;      /* direct, protection == 0, outside RADV VA window */
    uint64_t radv_bytes;          /* direct, inside RADV VA window [0x4000000000, 0x8000000000) */
    uint64_t radv_cpu_bytes;      /* subset of radv_bytes with CPU access */
    uint64_t radv_gpu_only_bytes; /* subset of radv_bytes with GPU-only access (no CPU) */
    uint64_t flex_bytes;          /* non-direct mappings with protection != 0 */
} PwDmemBreakdown;

typedef struct {
    uint64_t blocks; /* 2 MiB blocks something is mapped in */
    uint64_t split;  /* of them, the ones that take a page table */
    uint64_t block;  /* the block being looked at, while open */
    unsigned touches;
    int whole;
    int open;
} PwPageTableLane;

typedef struct {
    PwPageTableLane cpu, gpu;
    PwDmemBreakdown dmem;
} PwPageTables;

static inline void pw_page_tables_init(PwPageTables *t) { memset(t, 0, sizeof(*t)); }

static inline void pw_page_table_lane_close(PwPageTableLane *l)
{
    if (!l->open) return;
    l->blocks++;
    if (l->touches != 1 || !l->whole) l->split++;
    l->open = 0;
}

static inline void pw_page_table_lane_touch(PwPageTableLane *l, uint64_t block, int whole)
{
    if (l->open && l->block == block) {
        l->touches++;
        l->whole = 0;
        return;
    }
    pw_page_table_lane_close(l);
    l->open = 1;
    l->block = block;
    l->touches = 1;
    l->whole = whole;
}

/* [start, end): one mapping; `aligned` when it is direct memory whose physical
 * offset is as far into a 2 MiB block as its address is. */
static inline void pw_page_table_lane_add(PwPageTableLane *l, uint64_t start, uint64_t end, int aligned)
{
    const uint64_t mask = ((uint64_t)1 << PW_PAGE_TABLE_BLOCK_SHIFT) - 1;
    uint64_t first, last;

    if (end <= start) return;
    first = start >> PW_PAGE_TABLE_BLOCK_SHIFT;
    last = (end - 1) >> PW_PAGE_TABLE_BLOCK_SHIFT;
    if (first == last) {
        pw_page_table_lane_touch(l, first, aligned && !(start & mask) && !(end & mask));
        return;
    }
    pw_page_table_lane_touch(l, first, aligned && !(start & mask));
    if (last - first > 1) {
        /* the blocks inside: this mapping alone covers each of them */
        const uint64_t inside = last - first - 1;
        pw_page_table_lane_close(l);
        l->blocks += inside;
        if (!aligned) l->split += inside;
    }
    pw_page_table_lane_touch(l, last, aligned && !(end & mask));
}

/* One record of sceKernelVirtualQuery: protection 0 is a reservation, which
 * has no page table entries. flags bit 1: direct memory. */
static inline void pw_page_tables_add(PwPageTables *t, uint64_t start, uint64_t end, int64_t offset,
                                      int32_t protection, unsigned flags)
{
    const uint64_t mask = ((uint64_t)1 << PW_PAGE_TABLE_BLOCK_SHIFT) - 1;
    const int is_direct = (flags & PW_PAGE_TABLE_FLAG_DIRECT) != 0;
    const int has_cpu = (protection & PW_PAGE_TABLE_PROT_CPU) != 0;
    const int has_gpu = (protection & PW_PAGE_TABLE_PROT_GPU) != 0;
    const int aligned = is_direct && !(((uint64_t)offset ^ start) & mask);

    if (end > start) {
        const uint64_t size = end - start;
        const int is_radv = start >= PW_PAGE_TABLE_RADV_START && start < PW_PAGE_TABLE_RADV_END;
        if (is_direct) {
            if (is_radv) {
                t->dmem.radv_bytes += size;
                if (has_cpu) t->dmem.radv_cpu_bytes += size;
                else if (has_gpu) t->dmem.radv_gpu_only_bytes += size;
            } else if (has_cpu && has_gpu) {
                t->dmem.cpu_gpu_bytes += size;
            } else if (has_cpu) {
                t->dmem.cpu_only_bytes += size;
            } else if (has_gpu) {
                t->dmem.gpu_only_bytes += size;
            } else {
                t->dmem.noaccess_bytes += size;
            }
        } else if (protection != 0) {
            t->dmem.flex_bytes += size;
        }
    }

    if (has_cpu) pw_page_table_lane_add(&t->cpu, start, end, aligned);
    if (has_gpu) pw_page_table_lane_add(&t->gpu, start, end, aligned);
}

static inline void pw_page_tables_finish(PwPageTables *t)
{
    pw_page_table_lane_close(&t->cpu);
    pw_page_table_lane_close(&t->gpu);
}

#endif
