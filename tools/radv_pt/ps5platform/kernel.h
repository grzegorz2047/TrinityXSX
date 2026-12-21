/* Host-test declarations. No console headers or libraries required. */
#include <stdint.h>
#define PS5_KERNEL_PAGE_SIZE 16384u
#define PS5_KERNEL_DIRECT_ALIGNMENT 16384u
#define PS5_KERNEL_MAP_FIXED 1
#define PS5_KERNEL_PROT_CPU_READ 2
#define PS5_KERNEL_PROT_CPU_WRITE 4
#define PS5_KERNEL_PROT_GPU_READ 8
#define PS5_KERNEL_PROT_GPU_WRITE 16
int sceKernelReserveVirtualRange(void **,size_t,int,size_t);
int sceKernelMunmap(void *,size_t);
int sceKernelMprotect(void *,size_t,int);
int64_t sceKernelGetDirectMemorySize(void);
int sceKernelAvailableDirectMemorySize(int64_t,int64_t,size_t,int64_t*,size_t*);
int sceKernelMapDirectMemory(void**,size_t,int,int,int64_t,size_t);
int sceKernelAllocateDirectMemory(int64_t,int64_t,size_t,size_t,int,int64_t*);
int sceKernelReleaseDirectMemory(int64_t,size_t);
