/* Host test declarations only. */
#define PS5_AGC_INIT_VERSION 1u
struct ps5_agc_submit_description { const uint32_t *words; uint32_t word_count; };
int sceAgcInit(unsigned);
int sceAgcDriverSubmitDcb(struct ps5_agc_submit_description *);
int sceAgcSuspendPoint(void);
int sceAgcDriverSetTFRing(uintptr_t,uint32_t);
int sceAgcDriverSetHsOffchipParam(uint32_t,uint32_t);
