/* SPDX-License-Identifier: GPL-2.0-or-later */
/* synemu3: host-side video decode for the guest libdce shim (replaces the OMAP5 IVA-HD).
 *
 * Two layers:
 *  - vdec.c (portable): guest sessions, H.264 SPS/slice parsing for POC, display reordering,
 *    the OP_VDEC bridge op. No platform APIs.
 *  - a platform backend (this interface): decodes one Annex-B access unit and hands back the
 *    decoded picture(s) as NV12, each with the tag of the access unit it came from (so the order a
 *    backend delivers them in does not matter). vdec_vt.c = macOS VideoToolbox, vdec_mf.c = Windows
 *    Media Foundation, vdec_ffmpeg.c = Linux (FFmpeg's libavcodec, loaded at run time), vdec_none.c = stub.
 */
#ifndef VDEC_H
#define VDEC_H
#include <stddef.h>
#include <stdint.h>

typedef struct vdec_backend vdec_backend;
/* one decoded picture; planes are only valid during the call */
typedef void (*vdec_frame_cb)(void *user, int64_t tag, const uint8_t *y, int ystride, const uint8_t *uv, int uvstride,
                              int w, int h);

vdec_backend *vdec_backend_open(void);                     /* NULL: no decoder on this platform */
/* au: one access unit, Annex-B (start codes), may contain SPS/PPS/SEI; tag goes back with its picture.
 * n == 0: end of stream, deliver every picture still held. <0 on error. */
int  vdec_backend_decode(vdec_backend *b, const uint8_t *au, size_t n, int64_t tag, vdec_frame_cb cb, void *user);
void vdec_backend_close(vdec_backend *b);
const char *vdec_backend_name(void);

/* bridge op (vdec.c). a = op args, n = words; writes the reply into rep (cap bytes), returns its length */
uint32_t vdec_op(const uint32_t *a, uint32_t n, uint32_t *rep, uint32_t cap);

/* OP_VDEC sub-commands and reply layout (shared with src/shim/dce.c) */
enum { VDEC_OPEN = 1, VDEC_DECODE = 2, VDEC_CLOSE = 3, VDEC_RESET = 4 };
enum { VDEC_F_FLUSH = 1 };                  /* drain: return the next queued picture, no input */
/* reply: u32 hdr[8] = { status, w, h, poc, frametype, nqueued, 0, 0 } then NV12 (w*h + w*h/2)
 * status: 0 = picture follows, 1 = no picture (need more input / drained), <0 = error */
#define VDEC_HDR_WORDS 8
#endif
