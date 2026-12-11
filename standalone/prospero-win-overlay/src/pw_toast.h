/* SPDX-License-Identifier: LGPL-2.1-or-later */
#ifndef PW_TOAST_H
#define PW_TOAST_H
/*
 * Pure C rasterizer and fade/blend helper for semi-transparent top-right
 * in-game notification pills. Shared between the native GDI presenter
 * (native/wine64_main.c) and win32u's PS5 Vulkan toast overlay so both paths
 * draw the exact same pill.
 */
#include <stddef.h>
#include <stdint.h>

enum {
    PW_TOAST_WIDTH = 560,
    PW_TOAST_HEIGHT = 54,
    PW_TOAST_BYTES = PW_TOAST_WIDTH * PW_TOAST_HEIGHT * 4,
    PW_TOAST_FADE_IN_MS = 150,
    PW_TOAST_FADE_OUT_MS = 400,
    PW_TOAST_DEFAULT_DURATION_MS = 3300,
    PW_TOAST_ACCENT_MINT = 0,
    PW_TOAST_ACCENT_AMBER = 1,
    PW_TOAST_ACCENT_CORAL = 2,
};

#ifdef PW_TOAST_INTERNAL
#define PW_TOAST_API static
#else
#define PW_TOAST_API
#endif

/* Global fade opacity (0..255) at elapsed_ms into a duration_ms toast.
 * Returns 0 once expired (elapsed_ms >= duration_ms). */
PW_TOAST_API uint8_t pw_toast_opacity(uint64_t elapsed_ms, uint32_t duration_ms);

/* Rasterizes a 560x54 straight-alpha RGBA8 pill into rgba (capacity >=
 * PW_TOAST_BYTES). Returns 0 on success, -1 on invalid arguments. */
PW_TOAST_API int pw_toast_render_rgba8(uint8_t *rgba, size_t capacity,
                                       const char *line1, const char *line2, uint32_t accent);

#ifndef PW_TOAST_NO_BGRX8
/* Alpha-blends a 560x54 straight-alpha RGBA8 toast pill into a top-down BGRX8
 * frame in the top-right corner with global opacity (0..255), scaled smoothly
 * for the target frame dimensions. */
PW_TOAST_API void pw_toast_blend_bgrx8(uint8_t *dst_bgrx, uint32_t dst_w, uint32_t dst_h,
                                       uint32_t dst_stride, const uint8_t *toast_rgba,
                                       uint8_t opacity);
#endif

#endif
