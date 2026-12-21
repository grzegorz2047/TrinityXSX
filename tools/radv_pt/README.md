# PS5 RADV address packing checks

Run on Linux or WSL with Git, Python 3.10+ and a local PS5_Mesa repository containing the revision in `pins.env`. The test reads that commit with Git, applies the patch series in a temporary directory, and compiles the platform code with host substitutes for console calls. It uses no GPU or game data.

```sh
python3 -I -B tools/radv_pt/test.py --mesa /path/to/PS5_Mesa --cc gcc --ubsan
python3 -I -B tools/radv_pt/test.py --mesa /path/to/PS5_Mesa --cc clang
```

The runner compares the stack immediately before 0019 with the stack including 0019. It checks both original configurations, the two options separately and together, tracing, allocation rollback, packed neighbours, six concurrent workers, and a 4 GiB reservation with exactly enough and one too few spans. An intentional failed unmap verifies that the address stays unavailable.

The JSON counts distinct 2 MiB spans containing mapped 16 KiB pages. This approximates pressure on CPU page tables. Hardware counters, actual free physical memory, elapsed time and rendering correctness require a console run. The harness keeps all inputs live until the peak. Optional input files contain up to 2048 requests, one size in KiB per line. A prefix of `d` selects a direct buffer below 2048 KiB. Otherwise the value selects a sparse range up to 65536 KiB. For example, `d64` means a 64 KiB direct buffer.

## Console comparison

Keep the title, streaming pool, UCL settings, shader cache, and input timing constant. Compare at the same loading stage. Both new options default to off.

1. Establish the baseline with `RADV_PS5_PACK_SPARSE=1`.
2. Add only `RADV_PS5_PACK_WIDE=1` to cover sparse allocations above 4 MiB up to 16 MiB with a partial 2 MiB tail and alignment up to 64 KiB. This option requires sparse packing.
3. Return to the baseline and add only `RADV_PS5_PACK_SMALL_BO=1` for direct buffers below 2 MiB with alignment up to 64 KiB. Their physical allocations remain separate.
4. Combine the two when both pass individually. Keep the 32-bit window, capture/replay placement and 4 GiB virtual buffers unchanged.

Use `RADV_PS5_SPARSE_PT_TRACE=1` consistently for diagnostic comparisons. Sparse trace samples include cumulative `wide_hits`, `small_bo_hits` and `small_bo_retries`. The retry count measures rejected or displaced hints followed by ordinary placement. Compare native CPU/GPU table counts and available direct memory separately. Reject a change on new mapping errors, rendering regressions or worse headroom at equivalent progress. Disable the two new options to return to the existing policy.
