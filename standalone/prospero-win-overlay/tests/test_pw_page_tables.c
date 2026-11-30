/* The page-table estimate of native/pw_page_tables.h on mappings as
 * sceKernelVirtualQuery reports them. */
#include "../native/pw_page_tables.h"

#include <assert.h>
#include <stdio.h>

#define MIB ((uint64_t)1 << 20)
#define BASE ((uint64_t)0x4000000000)
enum { CPU = 0x03, CPU_GPU = 0x33, GPU = 0x30, DIRECT = 0x02, FLEXIBLE = 0x01 };

static PwPageTables run(const uint64_t (*maps)[5], unsigned count)
{
    PwPageTables t;
    pw_page_tables_init(&t);
    for (unsigned i = 0; i < count; i++)
        pw_page_tables_add(&t, maps[i][0], maps[i][1], (int64_t)maps[i][2], (int32_t)maps[i][3],
                           (unsigned)maps[i][4]);
    pw_page_tables_finish(&t);
    return t;
}

int main(void)
{
    PwPageTables t;

    /* Nothing mapped: nothing counted. */
    t = run(NULL, 0);
    assert(t.cpu.blocks == 0 && t.cpu.split == 0 && t.gpu.blocks == 0);

    /* 6 MiB of direct memory, all aligned: three superpages, no page tables. */
    {
        const uint64_t m[][5] = { { BASE, BASE + 6 * MIB, 64 * MIB, CPU_GPU, DIRECT } };
        t = run(m, 1);
        assert(t.cpu.blocks == 3 && t.cpu.split == 0);
        assert(t.gpu.blocks == 3 && t.gpu.split == 0);
    }

    /* The same with a physical offset 16 KiB off 2 MiB: every block takes one. */
    {
        const uint64_t m[][5] = { { BASE, BASE + 6 * MIB, 64 * MIB + 0x4000, CPU_GPU, DIRECT } };
        t = run(m, 1);
        assert(t.cpu.blocks == 3 && t.cpu.split == 3);
        assert(t.gpu.blocks == 3 && t.gpu.split == 3);
    }

    /* Starting 1 MiB into a block: the first and last blocks are partial, the
     * one inside is whole. */
    {
        const uint64_t m[][5] = { { BASE + 1 * MIB, BASE + 7 * MIB, 1 * MIB, CPU, DIRECT } };
        t = run(m, 1);
        assert(t.cpu.blocks == 4 && t.cpu.split == 2);
        assert(t.gpu.blocks == 0); /* no GPU access, none of the GPU's */
    }

    /* Two mappings sharing a block (a sparse texture with one 64 KiB page
     * bound and the rest on the zero block): one block, one page table. */
    {
        const uint64_t m[][5] = {
            { BASE, BASE + 64 * 1024, 128 * MIB, GPU, DIRECT },
            { BASE + 64 * 1024, BASE + 2 * MIB, 64 * 1024, GPU, DIRECT },
        };
        t = run(m, 2);
        assert(t.gpu.blocks == 1 && t.gpu.split == 1);
        assert(t.cpu.blocks == 0);
    }

    /* An untouched sparse texture: its whole granule on the zero block. */
    {
        const uint64_t m[][5] = { { BASE + 2 * MIB, BASE + 4 * MIB, 512 * MIB, GPU, DIRECT } };
        t = run(m, 1);
        assert(t.gpu.blocks == 1 && t.gpu.split == 0);
    }

    /* Flexible memory and reservations: flexible takes page tables, a
     * reservation (protection 0) nothing. */
    {
        const uint64_t m[][5] = {
            { BASE, BASE + 4 * MIB, 0, CPU, FLEXIBLE },
            { BASE + 4 * MIB, BASE + 64 * MIB, 0, 0, 0 },
        };
        t = run(m, 2);
        assert(t.cpu.blocks == 2 && t.cpu.split == 2);
    }

    /* A mapping ending inside a block and the next starting in it, then one
     * far away: the shared block counts once. */
    {
        const uint64_t m[][5] = {
            { BASE, BASE + 3 * MIB, 0, CPU, DIRECT },
            { BASE + 3 * MIB, BASE + 4 * MIB, 3 * MIB, CPU, DIRECT },
            { BASE + 100 * MIB, BASE + 102 * MIB, 100 * MIB, CPU, DIRECT },
        };
        t = run(m, 3);
        assert(t.cpu.blocks == 3 && t.cpu.split == 1);
    }

    /* A 3 GiB window is counted without walking its blocks one by one. */
    {
        const uint64_t m[][5] = { { BASE, BASE + 3072 * MIB, 0, CPU_GPU, DIRECT } };
        t = run(m, 1);
        assert(t.cpu.blocks == 1536 && t.cpu.split == 0 && t.gpu.split == 0);
        assert(t.dmem.radv_bytes == 3072 * MIB);
        assert(t.dmem.radv_cpu_bytes == 3072 * MIB);
        assert(t.dmem.radv_gpu_only_bytes == 0);
    }

    /* Direct-memory breakdown splits Wine/title mappings outside RADV from RADV and flexible memory. */
    {
        const uint64_t wine_base = (uint64_t)0x2000000000ULL;
        const uint64_t m[][5] = {
            { wine_base, wine_base + 10 * MIB, 0, CPU, DIRECT },
            { wine_base + 16 * MIB, wine_base + 24 * MIB, 16 * MIB, CPU_GPU, DIRECT },
            { wine_base + 32 * MIB, wine_base + 36 * MIB, 32 * MIB, GPU, DIRECT },
            { wine_base + 40 * MIB, wine_base + 42 * MIB, 40 * MIB, 0, DIRECT },
            { wine_base + 48 * MIB, wine_base + 54 * MIB, 0, CPU, FLEXIBLE },
            { wine_base + 64 * MIB, wine_base + 128 * MIB, 0, 0, 0 },
            { BASE, BASE + 12 * MIB, 64 * MIB, CPU_GPU, DIRECT },
            { BASE + 16 * MIB, BASE + 36 * MIB, 80 * MIB, GPU, DIRECT },
        };
        t = run(m, 8);
        assert(t.dmem.cpu_only_bytes == 10 * MIB);
        assert(t.dmem.cpu_gpu_bytes == 8 * MIB);
        assert(t.dmem.gpu_only_bytes == 4 * MIB);
        assert(t.dmem.noaccess_bytes == 2 * MIB);
        assert(t.dmem.flex_bytes == 6 * MIB);
        assert(t.dmem.radv_bytes == 32 * MIB);
        assert(t.dmem.radv_cpu_bytes == 12 * MIB);
        assert(t.dmem.radv_gpu_only_bytes == 20 * MIB);
        assert(t.dmem.phys_oom == 0);
        assert(t.dmem.phys_unique_bytes == 56 * MIB);
        assert(t.dmem.phys_cpu_only_bytes == 10 * MIB);
        assert(t.dmem.phys_gpu_bytes == 44 * MIB);
        assert(t.dmem.phys_radv_bytes == 32 * MIB);
        assert(t.dmem.phys_noaccess_only_bytes == 2 * MIB);
    }

    /* Aliased physical direct-memory offsets are deduplicated and classified conservatively (GPU beats CPU-only). */
    {
        const uint64_t wine_base = (uint64_t)0x2000000000ULL;
        const uint64_t m[][5] = {
            /* Full alias: same physical [0, 16M) mapped twice (CPU-only + CPU_GPU) */
            { wine_base, wine_base + 16 * MIB, 0, CPU, DIRECT },
            { wine_base + 32 * MIB, wine_base + 48 * MIB, 0, CPU_GPU, DIRECT },
            /* Partial alias: Wine CPU-only [16M, 36M) partially overlapped by RADV GPU [20M, 28M) */
            { wine_base + 64 * MIB, wine_base + 84 * MIB, 16 * MIB, CPU, DIRECT },
            { BASE, BASE + 8 * MIB, 20 * MIB, GPU, DIRECT },
            /* Disjoint noaccess-only physical range [40M, 44M) */
            { wine_base + 96 * MIB, wine_base + 100 * MIB, 40 * MIB, 0, DIRECT },
        };
        t = run(m, 5);
        assert(t.dmem.phys_oom == 0);
        /* VA sums count aliases once per mapping: 36M cpu_only + 16M cpu_gpu + 8M radv + 4M noaccess = 64M */
        assert(t.dmem.cpu_only_bytes == 36 * MIB);
        assert(t.dmem.cpu_gpu_bytes == 16 * MIB);
        assert(t.dmem.radv_bytes == 8 * MIB);
        assert(t.dmem.noaccess_bytes == 4 * MIB);
        /* Physical union is only 16M + 20M + 4M = 40M: 12M genuinely CPU-only, 24M GPU (8M RADV), 4M noaccess-only */
        assert(t.dmem.phys_unique_bytes == 40 * MIB);
        assert(t.dmem.phys_cpu_only_bytes == 12 * MIB);
        assert(t.dmem.phys_gpu_bytes == 24 * MIB);
        assert(t.dmem.phys_radv_bytes == 8 * MIB);
        assert(t.dmem.phys_noaccess_only_bytes == 4 * MIB);
        assert(t.dmem.phys_cpu_only_bytes + t.dmem.phys_gpu_bytes + t.dmem.phys_noaccess_only_bytes == t.dmem.phys_unique_bytes);
    }

    printf("page table estimate passed: superpages, offsets off 2 MiB, partial blocks, shared blocks, "
           "GPU-only and CPU-only mappings, flexible memory, reservations, dmem breakdown & phys union\n");
    return 0;
}
