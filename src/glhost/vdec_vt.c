/* SPDX-License-Identifier: GPL-2.0-or-later */
/* synemu3: VideoToolbox H.264 backend for vdec (macOS). Synchronous decode, NV12 output,
 * pictures delivered in decode order (no kVTDecodeFrame_EnableTemporalProcessing): vdec.c reorders. */
#include <VideoToolbox/VideoToolbox.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include "vdec.h"

struct vdec_backend {
    VTDecompressionSessionRef ses; CMVideoFormatDescriptionRef fmt;
    uint8_t sps[512], pps[512]; size_t spsn, ppsn; int changed;
    uint8_t *buf; size_t cap;
    vdec_frame_cb cb; void *user; int64_t tag;
};

const char *vdec_backend_name(void) { return "VideoToolbox"; }
vdec_backend *vdec_backend_open(void) { return calloc(1, sizeof(vdec_backend)); }

static void teardown(vdec_backend *b) {
    if (b->ses) { VTDecompressionSessionWaitForAsynchronousFrames(b->ses); VTDecompressionSessionInvalidate(b->ses); CFRelease(b->ses); b->ses = 0; }
    if (b->fmt) { CFRelease(b->fmt); b->fmt = 0; }
}
void vdec_backend_close(vdec_backend *b) { if (!b) return; teardown(b); free(b->buf); free(b); }

static void out_cb(void *ref, void *src, OSStatus st, VTDecodeInfoFlags fl, CVImageBufferRef img, CMTime pts, CMTime dur) {
    vdec_backend *b = (vdec_backend *)ref; (void)src; (void)fl; (void)pts; (void)dur;
    if (st != noErr || !img || !b->cb) { if (st != noErr) fprintf(stderr, "[vdec/vt] frame status %d\n", (int)st); return; }
    CVPixelBufferLockBaseAddress(img, kCVPixelBufferLock_ReadOnly);
    b->cb(b->user, b->tag,
          CVPixelBufferGetBaseAddressOfPlane(img, 0), (int)CVPixelBufferGetBytesPerRowOfPlane(img, 0),
          CVPixelBufferGetBaseAddressOfPlane(img, 1), (int)CVPixelBufferGetBytesPerRowOfPlane(img, 1),
          (int)CVPixelBufferGetWidthOfPlane(img, 0), (int)CVPixelBufferGetHeightOfPlane(img, 0));
    CVPixelBufferUnlockBaseAddress(img, kCVPixelBufferLock_ReadOnly);
}

static int setup(vdec_backend *b) {
    const uint8_t *ps[2] = { b->sps, b->pps }; size_t sz[2] = { b->spsn, b->ppsn }; OSStatus st;
    int pf = kCVPixelFormatType_420YpCbCr8BiPlanarVideoRange;
    CFMutableDictionaryRef at; CFNumberRef num; VTDecompressionOutputCallbackRecord cbr = { out_cb, b };
    teardown(b);
    st = CMVideoFormatDescriptionCreateFromH264ParameterSets(NULL, 2, ps, sz, 4, &b->fmt);
    if (st != noErr) { fprintf(stderr, "[vdec/vt] format description: %d\n", (int)st); return -1; }
    at = CFDictionaryCreateMutable(NULL, 0, &kCFTypeDictionaryKeyCallBacks, &kCFTypeDictionaryValueCallBacks);
    num = CFNumberCreate(NULL, kCFNumberSInt32Type, &pf);
    CFDictionarySetValue(at, kCVPixelBufferPixelFormatTypeKey, num);
    st = VTDecompressionSessionCreate(NULL, b->fmt, NULL, at, &cbr, &b->ses);
    CFRelease(num); CFRelease(at);
    if (st != noErr) { fprintf(stderr, "[vdec/vt] session: %d\n", (int)st); b->ses = 0; return -1; }
    { CMVideoDimensions d = CMVideoFormatDescriptionGetDimensions(b->fmt); fprintf(stderr, "[vdec/vt] session %dx%d\n", d.width, d.height); }
    return 0;
}

int vdec_backend_decode(vdec_backend *b, const uint8_t *d, size_t n, int64_t tag, vdec_frame_cb cb, void *user) {
    size_t i = 0, len = 0; OSStatus st; CMBlockBufferRef bb = 0; CMSampleBufferRef sb = 0; VTDecodeInfoFlags info = 0;
    if (b->cap < n + 64) { b->cap = n + 4096; b->buf = realloc(b->buf, b->cap); }
    /* Annex-B -> AVCC (4-byte lengths); parameter sets go to the format description */
    while (i + 3 <= n) {
        size_t s, e; int t;
        if (!(d[i] == 0 && d[i + 1] == 0 && d[i + 2] == 1)) { i++; continue; }
        s = i + 3; e = s;
        while (e + 3 <= n && !(d[e] == 0 && d[e + 1] == 0 && (d[e + 2] == 1 || (d[e + 2] == 0 && e + 3 < n && d[e + 3] == 1)))) e++;
        if (e + 3 > n) e = n;
        if (e <= s) { i = e; continue; }
        t = d[s] & 0x1f;
        if (t == 7 || t == 8) {
            uint8_t *dst = t == 7 ? b->sps : b->pps; size_t *dn = t == 7 ? &b->spsn : &b->ppsn;
            if (e - s <= sizeof b->sps && (*dn != e - s || memcmp(dst, d + s, e - s))) { memcpy(dst, d + s, e - s); *dn = e - s; b->changed = 1; }
        } else if (t >= 1 && t <= 5) {
            uint32_t L = (uint32_t)(e - s);
            b->buf[len] = L >> 24; b->buf[len + 1] = L >> 16; b->buf[len + 2] = L >> 8; b->buf[len + 3] = L;
            memcpy(b->buf + len + 4, d + s, L); len += 4 + L;
        }
        i = e;
    }
    if (b->changed && b->spsn && b->ppsn) { b->changed = 0; if (setup(b)) return -1; }
    if (!len) return 0;
    if (!b->ses) return -1;
    st = CMBlockBufferCreateWithMemoryBlock(NULL, NULL, len, kCFAllocatorDefault, NULL, 0, len, 0, &bb);
    if (st == noErr) st = CMBlockBufferReplaceDataBytes(b->buf, bb, 0, len);
    if (st == noErr) st = CMSampleBufferCreateReady(NULL, bb, b->fmt, 1, 0, NULL, 1, &len, &sb);
    if (st == noErr) {
        b->cb = cb; b->user = user; b->tag = tag;   /* synchronous: pictures come out of this call */
        st = VTDecompressionSessionDecodeFrame(b->ses, sb, 0, NULL, &info);
        VTDecompressionSessionWaitForAsynchronousFrames(b->ses);
        b->cb = 0;
    }
    if (sb) CFRelease(sb);
    if (bb) CFRelease(bb);
    return st == noErr ? 0 : -1;
}
