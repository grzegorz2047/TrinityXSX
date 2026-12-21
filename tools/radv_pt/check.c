/* Host-only model. Count distinct 2 MiB spans containing a mapped 16 KiB
 * page. No assumption that the hardware always uses one PT per span. */
#include <pthread.h>
#include "radv_ps5_platform.c"

#define G RADV_PS5_LARGE_BYTES
#define T (UINT64_C(64) << 10)
#define P RADV_PS5_PAGE_BYTES
#define BASE RADV_PS5_REGION_BASE
#define N 16384u
typedef struct radv_ps5_memory Mem;
static pthread_mutex_t lock = PTHREAD_MUTEX_INITIALIZER;
static unsigned char pages[N * (G / P)];
static unsigned used[N], spans, limit = N, calls, releases, granted;
static int fail_after = -1, unmap_error, displace;
static uint64_t committed;
static bool pack, wide, small;

int64_t sceKernelGetDirectMemorySize(void) { return 12LL << 30; }
int sceKernelAvailableDirectMemorySize(int64_t a,int64_t b,size_t c,int64_t *d,size_t *e) {
   (void)a; (void)b; (void)c; (void)d; (void)e; return -1;
}
int sceKernelReserveVirtualRange(void **p,size_t n,int f,size_t a) {
   (void)p; (void)n; (void)f; (void)a; return -1;
}
int sceKernelAllocateDirectMemory(int64_t lo,int64_t hi,size_t n,size_t al,int type,int64_t *phys) {
   assert(!lo && hi > 0 && n && !(n % P) && al >= P && type == RADV_PS5_DIRECT_TYPE);
   pthread_mutex_lock(&lock);
   committed += n;
   *phys = ++granted * (4 * G);
   pthread_mutex_unlock(&lock);
   return 0;
}
int sceKernelReleaseDirectMemory(int64_t phys, size_t n) {
   pthread_mutex_lock(&lock);
   assert(phys > 0 && n && committed >= n);
   ++releases;
   committed -= n;
   pthread_mutex_unlock(&lock);
   return 0;
}
int sceKernelMapDirectMemory(void **p,size_t n,int prot,int flags,int64_t phys,size_t al) {
   assert(n && !(n % P) && phys >= 0 && !(phys % P) && prot == RADV_PS5_PROTECTION);
   pthread_mutex_lock(&lock);
   if (fail_after == 0) {
      fail_after = -1;
      pthread_mutex_unlock(&lock);
      return -1;
   }
   if (fail_after > 0) --fail_after;
   if (displace) {
      assert(!flags);
      *p = (void *)(uintptr_t)(BASE + (N - 1) * G);
      displace = 0;
   }
   if (!*p) *p = (void *)(uintptr_t)RADV_PS5_WINDOW_BASE;
   uint64_t va = (uintptr_t)*p;
   assert(!(va % al));
   if (va != RADV_PS5_WINDOW_BASE) {
      assert(va >= BASE && va < BASE + N * G && n <= BASE + N * G - va);
      size_t first = (va - BASE) / P, end = first + n / P;
      unsigned required = 0;
      for (size_t j = first / (G / P); j <= (end - 1) / (G / P); ++j) required += !used[j];
      if (spans + required > limit) { pthread_mutex_unlock(&lock); return -1; }
      for (size_t j = first; j < end; ++j) {
         assert(!pages[j] || (flags && pages[j] != 3));
         if (!pages[j] && !used[j / (G / P)]++) ++spans;
         pages[j] = !flags ? 3 : phys ? 2 : 1;
      }
   }
   ++calls;
   pthread_mutex_unlock(&lock);
   return 0;
}
int sceKernelMunmap(void *p,size_t n) {
   if ((uintptr_t)p == RADV_PS5_WINDOW_BASE) return 0;
   pthread_mutex_lock(&lock);
   if (unmap_error) { pthread_mutex_unlock(&lock); return -1; }
   size_t start = ((uintptr_t)p - BASE) / P;
   assert(n && !(n % P) && start + n / P <= N * G / P);
   for (size_t j = start; j < start + n / P; ++j) {
      assert(pages[j]);
      pages[j] = 0;
      if (!--used[j / (G / P)]) --spans;
   }
   pthread_mutex_unlock(&lock);
   return 0;
}
static bool reserve(uint64_t bytes, Mem *m) {
   return radv_ps5_vrange_reserve(bytes, T, true, false, false, 0, m);
}
static void empty(void) {
   assert(!spans && !committed && granted == releases && !radv_ps5_sparse_pool.count);
   assert(!radv_ps5_sparse_active_count && !radv_ps5_sparse_active_bytes);
   for (unsigned j = 0; j < N / 64; ++j) assert(!radv_ps5_region.used[j]);
}
static void boundaries(void) {
   Mem a, b, c;
   assert(reserve(2 * G + 1, &a) && !!a.pool_id == wide);
   assert(a.bytes == (wide ? 2 * G + T : 3 * G));
   assert(reserve(3 * G, &b) && !b.pool_id);
   assert(reserve(8 * G + T, &c) && !c.pool_id);
   radv_ps5_vrange_release(&a); radv_ps5_vrange_release(&b); radv_ps5_vrange_release(&c);
   assert(!radv_ps5_vrange_reserve(T, 3 * T, true, false, false, 0, &a));
   assert(radv_ps5_vrange_reserve(T, 2 * T, true, false, false, 0, &a) && !a.pool_id);
   assert(radv_ps5_vrange_reserve(T, T, true, false, true, 0, &b) && !b.pool_id);
   uint64_t captured = (uintptr_t)b.cpu;
   assert(!radv_ps5_vrange_reserve(T, T, true, false, true, captured, &c));
   radv_ps5_vrange_release(&b);
   assert(radv_ps5_vrange_reserve(T, T, true, false, true, captured, &b) && (uintptr_t)b.cpu == captured);
   radv_ps5_vrange_release(&a); radv_ps5_vrange_release(&b);
   assert(radv_ps5_memory_alloc(P, P, true, &a) && !a.pool_id);
   radv_ps5_memory_free(&a);
   assert(radv_ps5_memory_alloc(P, 2 * T, false, &a) && !a.pool_id);
   assert(radv_ps5_memory_alloc(G, P, false, &b) && !b.pool_id);
   assert(radv_ps5_memory_alloc_replayable(T, T, false, 0, &c) && !c.pool_id);
   radv_ps5_memory_free(&a); radv_ps5_memory_free(&b); radv_ps5_memory_free(&c);
   empty();
}
static void neighbours(void) {
   Mem a, b, c;
   assert(radv_ps5_memory_alloc(P + 1, T, false, &a) && a.bytes == 2 * P && !!a.pool_id == small);
   assert(radv_ps5_memory_alloc(T, T, false, &b) && a.physical != b.physical);
   assert((uintptr_t)b.cpu - (uintptr_t)a.cpu == (small ? T : G));
   assert(reserve(2 * G + T, &c));
   assert(radv_ps5_vrange_bind(c.cpu, T, &b, 0));
   assert(!radv_ps5_vrange_bind(c.cpu, T, &b, T));
   radv_ps5_memory_free(&a);
   assert(radv_ps5_vrange_unbind(c.cpu, T));
   radv_ps5_vrange_release(&c);
   size_t page = ((uintptr_t)b.cpu - BASE) / P;
   assert(pages[page] == 3 && pages[page + T / P - 1] == 3);
   radv_ps5_memory_free(&b);
   empty();
}
static void faults(void) {
   Mem a;
   limit = 2;
   assert(!reserve(2 * G + T, &a) && !a.cpu);
   limit = N;
   empty();
   if (!small) return;
   for (int mode = 0; mode < 2; ++mode) {
      fail_after = mode ? -1 : 0;
      displace = mode;
      unsigned before = granted;
      assert(radv_ps5_memory_alloc(P, T, false, &a) && !a.pool_id && granted == before + 1);
      radv_ps5_memory_free(&a);
      empty();
   }
}
static void quarantine(void) {
   if (!small) return;
   Mem a,b;
   assert(radv_ps5_memory_alloc(P, P, false, &a));
   void *first = a.cpu;
   unmap_error = 1;
   radv_ps5_memory_free(&a);
   unmap_error = 0;
   assert(!a.cpu && radv_ps5_memory_alloc(P, P, false, &b) && b.cpu != first);
   radv_ps5_memory_free(&b);
   assert(spans == 1 && !committed);
}

static void bitmap(void) {
   struct radv_ps5_sparse_arena a = {0};
   uint32_t seed = 49;
   for (unsigned trial = 0; trial < 400; ++trial) {
      memset(&a, 0, sizeof(a));
      for (unsigned j = 0; j < trial % 37; ++j) {
         seed = seed * 1664525u + 1013904223u;
         unsigned k = (seed >> 10) % PS5_PACK_SLOTS;
         a.bits[k/64] |= UINT64_C(1) << (k%64);
      }
      for (unsigned n = 1; n <= (wide ? 256u : 64u); ++n) {
         unsigned expected = PS5_PACK_SLOTS, run = 0;
         for (unsigned j = 0; j < PS5_PACK_SLOTS; ++j) {
            run = ((a.bits[j/64] >> (j%64)) & 1) ? 0 : run + 1;
            if (run == n) { expected = j + 1 - n; break; }
         }
         assert(radv_ps5_pack_find(&a, n) == expected);
      }
   }
}
static void *worker(void *arg) {
   uint32_t seed = (uint32_t)(uintptr_t)arg;
   Mem slots[32] = {0};
   for (unsigned j = 0; j < 3000; ++j) {
      seed = seed * 1664525u + 1013904223u;
      unsigned k = (seed >> 13) % 32;
      Mem *m = &slots[k];
      if (k % 2) {
         if (m->cpu) radv_ps5_memory_free(m);
         else assert(radv_ps5_memory_alloc((1 + seed % 120) * P, T, false, m));
      } else if (m->cpu) radv_ps5_vrange_release(m);
      else assert(reserve((1 + seed % 255) * T, m));
   }
   for (unsigned k = 0; k < 32; ++k)
      if (k % 2) radv_ps5_memory_free(&slots[k]);
      else radv_ps5_vrange_release(&slots[k]);
   return NULL;
}
static void concurrent(void) {
   pthread_t threads[6];
   for (uintptr_t k = 0; k < 6; ++k) assert(!pthread_create(&threads[k], NULL, worker, (void *)(k + 17)));
   for (unsigned k = 0; k < 6; ++k) assert(!pthread_join(threads[k],NULL));
   empty();
}
static void distribution(const char *input) {
   Mem a[2048], big;
   bool is_direct[2048];
   unsigned n = 0, kib = 0, packed = 0;
   uint64_t expected_direct = 0;
   FILE *f = input ? fopen(input,"r") : NULL;
   assert(!input || f);
   calls = 0;
   while (f || n < 1280) {
      int prefix = f ? fgetc(f) : 0;
      if (prefix == EOF) break;
      assert(n < 2048);
      is_direct[n] = prefix == 'd';
      if (f) {
         if (!is_direct[n]) assert(ungetc(prefix, f) != EOF);
         assert(fscanf(f,"%u ",&kib) == 1);
      } else {
         kib = 64 * (1 + (n * 43u) % 191);
      }
      const uint64_t size = (uint64_t)kib << 10;
      assert(kib && size <= 32 * G);
      if (is_direct[n]) {
         assert(size < G && radv_ps5_memory_alloc(size, P, false, &a[n]));
         expected_direct += align64(size, P);
      } else {
         assert(reserve(size, &a[n]));
      }
      assert(a[n].bytes >= size);
      packed += !!a[n++].pool_id;
   }
   if (f) { assert(feof(f)); fclose(f); }
   assert(n && committed == expected_direct);
   unsigned start = spans, maps = calls;
   assert(start + 2048 <= N);
   limit = start + 2047;
   assert(!reserve(UINT64_C(4) << 30, &big) && !big.cpu && spans == start);
   limit = start + 2048;
   assert(reserve(UINT64_C(4) << 30, &big) && !big.pool_id && spans == start + 2048);
   limit = N;
   radv_ps5_vrange_release(&big);
   printf("ranges %u %u %u %u %" PRIu64 "\n", n, packed, start, maps, committed);
   for (unsigned parity = 0; parity < 2; ++parity) {
      for (unsigned i = parity; i < n; i += 2) {
         if (is_direct[i]) radv_ps5_memory_free(&a[i]);
         else radv_ps5_vrange_release(&a[i]);
      }
   }
   empty();
}
static void direct(void) {
   const uint64_t sizes[] = {P, 4*P, 8*P, 16*P, 32*P, 48*P, 64*P, 96*P};
   Mem a[512];
   unsigned packed = 0;
   calls = 0;
   for (unsigned k = 0; k < 512; ++k) {
      assert(radv_ps5_memory_alloc(sizes[k%8], P, false, &a[k]));
      assert(a[k].bytes == sizes[k%8]);
      packed += !!a[k].pool_id;
   }
   printf("direct 512 %u %u %u %" PRIu64 "\n", packed, spans, calls, committed);
   for (unsigned k = 0; k < 512; ++k) radv_ps5_memory_free(&a[(k*73)%512]);
   empty();
}
int main(int argc, char **argv) {
   assert(radv_ps5_granules_init(&radv_ps5_region, BASE, G*N, G));
   radv_ps5_zero_physical = 0;
   pack = radv_ps5_parse_env_bool("RADV_PS5_PACK_SPARSE");
   wide = pack && radv_ps5_parse_env_bool("RADV_PS5_PACK_WIDE");
   small = radv_ps5_parse_env_bool("RADV_PS5_PACK_SMALL_BO");
   boundaries(); neighbours(); faults(); bitmap(); concurrent();
   distribution(NULL);
   for (int i = 1; i < argc; ++i) distribution(argv[i]);
   direct(); quarantine();
   free(radv_ps5_region.used);
   puts("PASS");
}
