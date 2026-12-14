/* SPDX-License-Identifier: GPL-2.0-or-later */
/* synemu3: vdec backend on FFmpeg's libavcodec (Linux).
 *
 * libavcodec is loaded at run time (dlopen), so glhost has no build dependency on FFmpeg and runs without it
 * (no video then, as with vdec_none.c). Search order: GLHOST_AVCODEC=/path/libavcodec.so, then the system's
 * libavcodec.so.62 .. .58 (Debian/Ubuntu: apt install libavcodec58 or newer).
 *
 * Only functions and option names are used, plus the leading members of AVPacket and AVFrame, which have the
 * same layout in libavcodec 58..62 / libavutil 56..60:
 *   AVPacket { AVBufferRef *buf; int64_t pts, dts; uint8_t *data; int size; }
 *   AVFrame  { uint8_t *data[8]; int linesize[8]; uint8_t **extended_data; int width, height, nb_samples, format;
 *              [int key_frame (until libavutil 59)]; int pict_type; AVRational sample_aspect_ratio; int64_t pts; }
 * pts sits at byte 136 on 64-bit hosts in all of them (with or without key_frame, thanks to its 8-byte alignment).
 *
 * The decoder runs single-threaded with low_delay, so a picture comes out of the call that decoded it, as with
 * VideoToolbox; its pts carries the access unit's tag in any case.
 */
#include <dlfcn.h>
#include <errno.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include "vdec.h"

typedef struct { void *buf; int64_t pts, dts; uint8_t *data; int size; } pkt_head;
typedef struct { uint8_t *data[8]; int linesize[8]; uint8_t **ext; int width, height, nb_samples, format; } frm_head;
#define FRAME_PTS_OFFSET 136
_Static_assert(sizeof(void *) == 8, "FRAME_PTS_OFFSET is for 64-bit hosts");
#define PIX_YUV420P  0
#define PIX_YUVJ420P 12
#define PIX_NV12     23

static struct {
    int tried, ok;
    unsigned (*version)(void);
    const void *(*find_decoder_by_name)(const char *);
    void *(*alloc_context3)(const void *);
    int (*open2)(void *, const void *, void **);
    void (*free_context)(void **);
    int (*send_packet)(void *, const void *);
    int (*receive_frame)(void *, void *);
    void *(*packet_alloc)(void);
    int (*new_packet)(void *, int);
    void (*packet_unref)(void *);
    void (*packet_free)(void **);
    void *(*frame_alloc)(void);
    void (*frame_free)(void **);
    void (*frame_unref)(void *);
    void (*flush_buffers)(void *);
    int (*opt_set)(void *, const char *, const char *, int);
} lav;

struct vdec_backend {
    void *ctx, *pkt, *frm;
    uint8_t *uv; size_t uvcap;                  /* NV12 chroma for planar output */
    int drained;                                /* sent the end of stream: takes no packet until flushed */
};

static int load(void)
{
    static const char *const sys[] = { "libavcodec.so.62", "libavcodec.so.61", "libavcodec.so.60", "libavcodec.so.59",
                                       "libavcodec.so.58", "libavcodec.so" };
    const char *env = getenv("GLHOST_AVCODEC");
    void *h = NULL;
    size_t i;
    if (lav.tried) return lav.ok;
    lav.tried = 1;
    if (env && *env) h = dlopen(env, RTLD_NOW | RTLD_LOCAL);
    for (i = 0; !h && i < sizeof sys / sizeof *sys; i++) h = dlopen(sys[i], RTLD_NOW | RTLD_LOCAL);
    if (!h) { fprintf(stderr, "[vdec/ffmpeg] no libavcodec found (install libavcodec, or set GLHOST_AVCODEC): no video\n"); return 0; }
#define SYM(f, n) do { *(void **)&lav.f = dlsym(h, n); \
        if (!lav.f) { fprintf(stderr, "[vdec/ffmpeg] libavcodec lacks %s: no video\n", n); return 0; } } while (0)
    SYM(version, "avcodec_version");
    SYM(find_decoder_by_name, "avcodec_find_decoder_by_name");
    SYM(alloc_context3, "avcodec_alloc_context3");
    SYM(open2, "avcodec_open2");
    SYM(flush_buffers, "avcodec_flush_buffers");
    SYM(free_context, "avcodec_free_context");
    SYM(send_packet, "avcodec_send_packet");
    SYM(receive_frame, "avcodec_receive_frame");
    SYM(packet_alloc, "av_packet_alloc");
    SYM(new_packet, "av_new_packet");
    SYM(packet_unref, "av_packet_unref");
    SYM(packet_free, "av_packet_free");
    SYM(frame_alloc, "av_frame_alloc");          /* libavutil, loaded as a dependency */
    SYM(frame_free, "av_frame_free");
    SYM(frame_unref, "av_frame_unref");
    SYM(opt_set, "av_opt_set");
#undef SYM
    if ((lav.version() >> 16) < 58) { fprintf(stderr, "[vdec/ffmpeg] libavcodec %u is too old: no video\n", lav.version() >> 16); return 0; }
    fprintf(stderr, "[vdec/ffmpeg] libavcodec %u.%u\n", lav.version() >> 16, (lav.version() >> 8) & 0xff);
    lav.ok = 1;
    return 1;
}

const char *vdec_backend_name(void) { return "ffmpeg"; }

void vdec_backend_close(vdec_backend *b)
{
    if (!b) return;
    if (b->ctx) lav.free_context(&b->ctx);
    if (b->pkt) lav.packet_free(&b->pkt);
    if (b->frm) lav.frame_free(&b->frm);
    free(b->uv);
    free(b);
}

vdec_backend *vdec_backend_open(void)
{
    const void *codec;
    vdec_backend *b;
    if (!load() || !(codec = lav.find_decoder_by_name("h264"))) return NULL;
    b = calloc(1, sizeof *b);
    if (!b) return NULL;
    b->ctx = lav.alloc_context3(codec);
    b->pkt = lav.packet_alloc();
    b->frm = lav.frame_alloc();
    if (!b->ctx || !b->pkt || !b->frm) { vdec_backend_close(b); return NULL; }
    lav.opt_set(b->ctx, "threads", "1", 0);
    lav.opt_set(b->ctx, "flags", "+low_delay", 0);
    if (lav.open2(b->ctx, codec, NULL) < 0) { fprintf(stderr, "[vdec/ffmpeg] cannot open the H.264 decoder\n"); vdec_backend_close(b); return NULL; }
    return b;
}

static void deliver(vdec_backend *b, vdec_frame_cb cb, void *user)
{
    frm_head *f = b->frm;
    int64_t tag;
    memcpy(&tag, (uint8_t *)b->frm + FRAME_PTS_OFFSET, sizeof tag);
    if (f->format == PIX_NV12) {
        cb(user, tag, f->data[0], f->linesize[0], f->data[1], f->linesize[1], f->width, f->height);
    } else if (f->format == PIX_YUV420P || f->format == PIX_YUVJ420P) {
        int cw = (f->width + 1) / 2, ch = (f->height + 1) / 2, x, y;
        size_t need = (size_t)cw * 2 * ch;
        if (b->uvcap < need) { free(b->uv); b->uv = malloc(need); b->uvcap = b->uv ? need : 0; }
        if (!b->uv) return;
        for (y = 0; y < ch; y++) {
            const uint8_t *u = f->data[1] + (size_t)y * f->linesize[1], *v = f->data[2] + (size_t)y * f->linesize[2];
            uint8_t *d = b->uv + (size_t)y * cw * 2;
            for (x = 0; x < cw; x++) { d[2 * x] = u[x]; d[2 * x + 1] = v[x]; }
        }
        cb(user, tag, f->data[0], f->linesize[0], b->uv, cw * 2, f->width, f->height);
    } else {
        static int warned;
        if (!warned++) fprintf(stderr, "[vdec/ffmpeg] unexpected pixel format %d\n", f->format);
    }
}

static void receive_all(vdec_backend *b, vdec_frame_cb cb, void *user)
{
    while (lav.receive_frame(b->ctx, b->frm) >= 0) {
        deliver(b, cb, user);
        lav.frame_unref(b->frm);
    }
}

int vdec_backend_decode(vdec_backend *b, const uint8_t *au, size_t n, int64_t tag, vdec_frame_cb cb, void *user)
{
    int r;
    if (!b) return -1;
    if (n) {
        pkt_head *p;
        /* after a drain libavcodec answers every packet with end of file until it is flushed */
        if (b->drained) { lav.flush_buffers(b->ctx); b->drained = 0; }
        if (lav.new_packet(b->pkt, (int)n) < 0) return -1;
        p = b->pkt;
        memcpy(p->data, au, n);
        p->pts = p->dts = tag;
        r = lav.send_packet(b->ctx, b->pkt);
        if (r == -EAGAIN) { receive_all(b, cb, user); r = lav.send_packet(b->ctx, b->pkt); }   /* output full */
        lav.packet_unref(b->pkt);
    } else {
        if (b->drained) return 0;                /* a flush is repeated until the guest's queue is empty */
        b->drained = 1;
        r = lav.send_packet(b->ctx, NULL);       /* end of stream: drain */
    }
    if (r < 0) return -1;
    receive_all(b, cb, user);
    return 0;
}
