/* SPDX-License-Identifier: GPL-2.0-or-later */
/* synemu3: libdce.so.1 replacement. The real libdce forwards XDM codec calls over
 * /dev/rpmsg-dce to the IVA-HD on the IPU, which the VM does not have. This one sends each
 * H.264 access unit to the host (GB_VDEC, glhost/vdec.c), which decodes it and returns
 * pictures in display order as NV12; we copy them into the output buffers the caller lent us.
 *
 * Buffer protocol (XDM 1.0 IVIDDEC3, as used by ivahd_video_decoder-omap5430.so):
 *  - each process() lends one output buffer (inArgs.inputID, outBufs desc[0]=luma, desc[1]=chroma);
 *  - we hold lent buffers in a FIFO; when the host returns a picture, the oldest held buffer gets
 *    it and is reported in the same call as outputID (display) and freeBufID (no longer a ref);
 *  - after XDM_FLUSH, process() drains the host queue; when it is empty, all held buffers are
 *    returned in freeBufID and process() fails, which ends the caller's flush loop.
 * Struct offsets are those of TI XDM (ividdec3.h, 32-bit ARM). */
#include "gb.h"

extern int snprintf(char *, unsigned long, const char *, ...);
extern void *memmove(void *, const void *, unsigned long);
static void L(const char *s, u32 a, u32 b, u32 c) { gb_logv(s, a, b, c); }
#define RD(p, o) (*(s32 *)((u8 *)(p) + (o)))
#define WR(p, o, v) (*(s32 *)((u8 *)(p) + (o)) = (s32)(v))

/* GB_VDEC (keep in sync with src/glhost/vdec.h) */
enum { VDEC_OPEN = 1, VDEC_DECODE = 2, VDEC_CLOSE = 3, VDEC_RESET = 4 };
#define VDEC_F_FLUSH 1
#define VDEC_HDR_WORDS 8

enum { XDM_GETSTATUS = 0, XDM_SETPARAMS = 1, XDM_RESET = 2, XDM_SETDEFAULT = 3, XDM_FLUSH = 4, XDM_GETBUFINFO = 5, XDM_GETVERSION = 6 };
#define EOK 0
#define EFAIL (-1)
#define EUNSUPPORTED (-3)

#define NHOLD 24
typedef struct { s32 id; u8 *y, *uv; } held_t;
typedef struct {
    u32 magic; char name[32];
    s32 maxw, maxh, stride, dispmode;
    held_t h[NHOLD]; u32 nh;
    int flushing, nproc, nout, host_ok;
    u8 bufdesc[256];            /* displayBufs in pointer mode */
} codec_t;
#define MAGIC 0x44434531

/* ---------------- host bridge ----------------
 * Returns <0 error, 1 no picture, or 0x10000|frameType when a picture was copied into dst
 * (its size goes to pw, ph). */
static s32 host(u32 cmd, codec_t *c, u32 fl, const u8 *d, u32 n, held_t *dst, s32 *pw, s32 *ph) {
    u32 *p, len; const u32 *rep; s32 st;
    gb_lock();
    p = gb_put(GB_VDEC, 4 + (n + 3) / 4);
    p[0] = cmd; p[1] = (u32)c; p[2] = fl; p[3] = n;
    if (n) memcpy(p + 4, d, n);
    len = gb_call(&rep);
    st = len >= 4 ? (s32)rep[0] : -1;
    if (st == 0 && dst) {
        u32 w = rep[1], h = rep[2], r; const u8 *src = (const u8 *)(rep + VDEC_HDR_WORDS);
        if (len < VDEC_HDR_WORDS * 4 + w * h + w * ((h + 1) / 2) || (s32)w > c->stride) st = -2;
        else {
            for (r = 0; r < h; r++) memcpy(dst->y + r * c->stride, src + r * w, w);
            src += w * h;
            for (r = 0; r < (h + 1) / 2; r++) memcpy(dst->uv + r * c->stride, src + r * w, w);
            if (pw) *pw = w;
            if (ph) *ph = h;
            st = 0x10000 | (rep[4] & 0xff);
            c->nout++;
        }
    }
    gb_unlock();
    return st;
}

/* ---------------- Engine ---------------- */
static int engine_dummy;
void *Engine_open(const char *name, void *attrs, s32 *ec) { if (ec) *ec = 0; L("dce: Engine_open", 0, 0, 0); if (name) gb_log(name); return &engine_dummy; }
void Engine_close(void *e) {}
void *gEngineHandle; void *MmRpcHandle; const char *DCE_DEVICE_NAME = "/dev/rpmsg-dce"; int dce_debug;
void *dce_alloc(int sz) { return calloc(1, sz > 0 ? sz : 1); }
void dce_free(void *p) { free(p); }
void *memplugin_alloc(int sz, int h, int region, int a, int b) { return calloc(1, sz > 0 ? sz : 1); }
void memplugin_free(void *p) { free(p); }
s32 memplugin_share(void *p) { return -1; }
s32 memplugin_xlate(void *p) { return 0; }
int initSHMHandler(void) { return 0; }
int deinitSHMHandler(void) { return 0; }
int SHM_alloc(int n, void *o) { return -1; }
int SHM_free(void *o) { return 0; }

/* ---------------- VIDDEC3 ---------------- */
void *VIDDEC3_create(void *engine, const char *name, void *params) {
    codec_t *c = (codec_t *)calloc(1, sizeof(codec_t)); u32 l = name ? strlen(name) : 0;
    c->magic = MAGIC; if (l > 31) l = 31; if (l) memcpy(c->name, name, l);
    if (params) { c->maxh = RD(params, 4); c->maxw = RD(params, 8); if (RD(params, 0) > 0x38) c->dispmode = RD(params, 0x38); }
    c->stride = (((c->maxw + 15) & ~15) + 191) & ~127;      /* the plugin's own luma pitch rule */
    c->host_ok = host(VDEC_OPEN, c, 0, 0, 0, 0, 0, 0) == 0;
    L("dce: VIDDEC3_create", c->maxw, c->maxh, c->stride | (c->dispmode << 16) | (c->host_ok << 24)); gb_log(c->name);
    if (!c->host_ok) { free(c); return 0; }
    return c;
}
void VIDDEC3_delete(void *h) {
    codec_t *c = (codec_t *)h;
    if (!c || c->magic != MAGIC) return;
    host(VDEC_CLOSE, c, 0, 0, 0, 0, 0, 0); c->magic = 0; free(c);
}
s32 VIDDEC3_control(void *h, s32 cmd, void *dyn, void *status) {
    codec_t *c = (codec_t *)h;
    if (!c || c->magic != MAGIC) return EFAIL;
    { static int n; if (n++ < 12) L("dce: VIDDEC3_control", cmd, status ? RD(status, 0) : 0, 0); }
    switch (cmd) {
    case XDM_FLUSH: c->flushing = 1; return EOK;
    case XDM_RESET: host(VDEC_RESET, c, 0, 0, 0, 0, 0, 0); c->nh = 0; c->flushing = 0; return EOK;
    case XDM_GETSTATUS: case XDM_GETBUFINFO:
        if (status) {
            s32 sz = RD(status, 0);
            if (sz >= 8) WR(status, 4, 0);
            if (sz >= 0x24) { WR(status, 0x1c, c->maxh); WR(status, 0x20, c->maxw); }
            if (sz >= 0x1c) { WR(status, 0x14, NHOLD); WR(status, 0x18, 1); }
        }
        return EOK;
    default: return EOK;          /* SETPARAMS / SETDEFAULT / GETVERSION ... */
    }
}
extern u32 synemu_video[2];               /* libscreen.so.1 (screen.c): crops the padding when the buffer is shown */
/* fill one IVIDEO2_BufDesc (252 bytes) describing a picture in held buffer h */
static void desc(codec_t *c, u8 *d, held_t *h, s32 w, s32 hh, s32 ftype) {
    memset(d, 0, 0xfc);
    WR(d, 0x00, 2);                                   /* numPlanes */
    WR(d, 0x08, 1);                                   /* dataLayout: IVIDEO_FIELD_INTERLEAVED */
    WR(d, 0x0c, h->y);  *(short *)(d + 0x10) = 0;     /* planeDesc[0].buf, memType RAW */
    WR(d, 0x14, c->stride * hh);
    WR(d, 0x20, h->uv); *(short *)(d + 0x24) = 0;     /* planeDesc[1] */
    WR(d, 0x28, c->stride * hh / 2);
    WR(d, 0x9c, c->stride); WR(d, 0xa0, c->stride);   /* imagePitch[0..1] */
    WR(d, 0xa8, 0); WR(d, 0xac, 0); WR(d, 0xb0, w); WR(d, 0xb4, hh);   /* imageRegion */
    WR(d, 0xb8, 0); WR(d, 0xbc, 0); WR(d, 0xc0, w); WR(d, 0xc4, hh);   /* activeFrameRegion */
    WR(d, 0xcc, ftype);                               /* frameType */
    WR(d, 0xd0, 1);                                   /* topFieldFirstFlag */
    WR(d, 0xe0, 0);                                   /* contentType: IVIDEO_PROGRESSIVE */
    WR(d, 0xe4, 1);                                   /* chromaFormat: XDM_YUV_420SP */
}
s32 VIDDEC3_process(void *hd, void *inBufs, void *outBufs, void *inArgs, void *outArgs) {
    codec_t *c = (codec_t *)hd; s32 id, nb, st, nfree = 0, pw = 0, ph = 0; u8 *in = 0;
    if (!c || c->magic != MAGIC || !inArgs || !outArgs) return EFAIL;
    nb = RD(inArgs, 4); id = RD(inArgs, 8);              /* IVIDDEC3_InArgs: size, numBytes, inputID */
    if (inBufs && RD(inBufs, 0) > 0) in = (u8 *)RD(inBufs, 4);
    /* clear what we report */
    WR(outArgs, 4, 0); WR(outArgs, 8, 0);
    memset((u8 *)outArgs + 0x0c, 0, 0x50); memset((u8 *)outArgs + 0x158, 0, 0x50);
    WR(outArgs, 0x1a8, 0); WR(outArgs, 0x1ac, c->dispmode);
    if (id && outBufs && RD(outBufs, 0) >= 1) {        /* take the lent buffer */
        u8 *y = (u8 *)RD(outBufs, 4), *uv = y + c->stride * ((((c->maxh + 15) & ~15) + 31 & ~31) + 96);
        /* desc[1] is only a usable pointer if it lies inside the buffer: the plugin derives it from the buffer's
           (fake) physical address in the IVA-HD's address space, which is not a pointer in this process */
        if (RD(outBufs, 0) >= 2) { u8 *u = (u8 *)RD(outBufs, 0x18); u32 sz = (u32)RD(outBufs, 0x0c); if (u > y && u < y + sz) uv = u; }
        if (c->nh < NHOLD) { c->h[c->nh].id = id; c->h[c->nh].y = y; c->h[c->nh].uv = uv; c->nh++; }
        else { WR(outArgs, 0x158, id); nfree = 1; }   /* cannot hold more: give it straight back */
        if (c->nproc < 3) L("dce: lent", id, (u32)y, (u32)(uv - y));
    }
    if (nb > 0 && in) c->flushing = 0;
    c->nproc++;
    st = c->nh ? host(VDEC_DECODE, c, c->flushing ? VDEC_F_FLUSH : 0, nb > 0 && in ? in : 0, nb > 0 && in ? nb : 0, &c->h[0], &pw, &ph) : -1;
    WR(outArgs, 8, nb > 0 ? nb : 0);                   /* bytesConsumed: whole AU */
    if (st > 0 && (st & 0x10000)) {                    /* picture in the oldest held buffer */
        held_t h = c->h[0]; s32 w = pw, hh = ph, ft = st & 0xff;
        synemu_video[0] = pw; synemu_video[1] = ph;
        memmove(&c->h[0], &c->h[1], (c->nh - 1) * sizeof(held_t)); c->nh--;
        WR(outArgs, 0x0c, h.id);
        WR(outArgs, 0x158 + nfree * 4, h.id);
        WR(outArgs, 0x1a8, c->nh ? 1 : 0);
        desc(c, (u8 *)outArgs + 0x5c, &h, w, hh, ft);
        if (c->dispmode == 1) { desc(c, c->bufdesc, &h, w, hh, ft); WR(outArgs, 0x1b0, c->bufdesc); WR(outArgs, 0x1b4, 0); }
        else desc(c, (u8 *)outArgs + 0x1b0, &h, w, hh, ft);
        if (c->nout <= 3) L("dce: out", h.id, w, hh);
        return EOK;
    }
    WR(outArgs, 0x1a8, c->nh ? 1 : 0);
    if (c->flushing || st < 0) {                       /* drained (or broken): hand everything back */
        u32 i;
        for (i = 0; i < c->nh && nfree < 19; i++) WR(outArgs, 0x158 + 4 * nfree++, c->h[i].id);
        c->nh = 0; WR(outArgs, 0x1a8, 0);
        if (st < 0 && !c->flushing) { static int ne; if (ne++ < 8) L("dce: host error", st, nb, 0); WR(outArgs, 4, 0x8000); }
        return EFAIL;
    }
    return EOK;                                        /* need more input */
}

/* ---------------- unsupported codec families ---------------- */
void *VIDDEC2_create(void *e, const char *n, void *p) { return 0; }
s32 VIDDEC2_control(void *h, s32 c, void *d, void *s) { return EUNSUPPORTED; }
s32 VIDDEC2_process(void *h, void *i, void *o, void *a, void *b) { return EFAIL; }
void VIDDEC2_delete(void *h) {}
void *VIDENC2_create(void *e, const char *n, void *p) { return 0; }
s32 VIDENC2_control(void *h, s32 c, void *d, void *s) { return EUNSUPPORTED; }
s32 VIDENC2_process(void *h, void *i, void *o, void *a, void *b) { return EFAIL; }
void VIDENC2_delete(void *h) {}
