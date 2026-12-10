/* SPDX-License-Identifier: GPL-2.0-or-later */
/* synemu3: portable part of the host video decoder (see vdec.h).
 * The backend returns pictures in decode order; this file computes each picture's POC from the
 * bitstream and keeps a small reorder queue so the guest receives pictures in display order,
 * one per process() call, exactly like an XDM decoder with a display delay. */
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include "vdec.h"

/* ---------------- H.264 bit reader (on RBSP, emulation prevention removed) ---------------- */
typedef struct { const uint8_t *p; size_t n, bit; } br_t;
static uint32_t rb(br_t *b, int k) { uint32_t v = 0; while (k--) { size_t i = b->bit >> 3; v = (v << 1) | (i < b->n ? (b->p[i] >> (7 - (b->bit & 7))) & 1 : 0); b->bit++; } return v; }
static uint32_t ue(br_t *b) { int z = 0; while (!rb(b, 1) && z < 32) z++; return z ? ((1u << z) - 1 + rb(b, z)) : 0; }
static int32_t se(br_t *b) { uint32_t k = ue(b); return (k & 1) ? (int32_t)((k + 1) / 2) : -(int32_t)(k / 2); }
static size_t unescape(const uint8_t *s, size_t n, uint8_t *d, size_t cap) {
    size_t i, o = 0; int z = 0;
    for (i = 0; i < n && o < cap; i++) { if (z >= 2 && s[i] == 3) { z = 0; continue; } d[o++] = s[i]; z = s[i] ? 0 : z + 1; }
    return o;
}

typedef struct { int valid, log2_fn, poc_type, log2_poc, frame_mbs_only, sep_plane, reorder; } sps_t;
typedef struct { int valid, sps; } pps_t;

typedef struct { uint8_t *nv12; int w, h, poc, type; uint32_t key_hi; } pic_t;
#define QMAX 20
typedef struct sess {
    uint32_t id; vdec_backend *be;
    sps_t sps[32]; pps_t pps[256];
    int prev_msb, prev_lsb, epoch, dorder;
    /* the access unit being decoded */
    int cur_poc, cur_type, cur_valid;
    pic_t q[QMAX]; int nq;
    int depth;
    /* per access unit, by tag: what its picture is (backends may deliver pictures later / reordered) */
    int64_t tag; struct { int poc, type; uint32_t epoch; } meta[64];
} sess_t;
static sess_t *S[16];

static void parse_sps(sess_t *s, const uint8_t *r, size_t n) {
    br_t b = { r, n, 8 }; int prof, id, i, j; sps_t t; memset(&t, 0, sizeof t);
    prof = rb(&b, 8); rb(&b, 16); id = ue(&b); if (id > 31) return;
    if (prof == 100 || prof == 110 || prof == 122 || prof == 244 || prof == 44 || prof == 83 || prof == 86 || prof == 118 || prof == 128 || prof == 138 || prof == 139 || prof == 134 || prof == 135) {
        int cf = ue(&b); if (cf == 3) t.sep_plane = rb(&b, 1);
        ue(&b); ue(&b); rb(&b, 1);
        if (rb(&b, 1)) for (i = 0; i < (cf != 3 ? 8 : 12); i++) if (rb(&b, 1)) {
            int last = 8, next = 8, sz = i < 6 ? 16 : 64;
            for (j = 0; j < sz; j++) { if (next) next = (last + se(&b) + 256) % 256; last = next ? next : last; }
        }
    }
    t.log2_fn = ue(&b) + 4; t.poc_type = ue(&b);
    if (t.poc_type == 0) t.log2_poc = ue(&b) + 4;
    else if (t.poc_type == 1) { int k; rb(&b, 1); se(&b); se(&b); k = ue(&b); for (i = 0; i < k && i < 256; i++) se(&b); }
    { int refs = ue(&b); rb(&b, 1); ue(&b); ue(&b); t.frame_mbs_only = rb(&b, 1);
      /* without VUI max_num_reorder_frames, allow as many as there are reference frames, +1 */
      t.reorder = refs + 1; }
    t.valid = 1; s->sps[id] = t;
}
static void parse_pps(sess_t *s, const uint8_t *r, size_t n) {
    br_t b = { r, n, 8 }; uint32_t id = ue(&b), sid = ue(&b);
    if (id < 256 && sid < 32) { s->pps[id].valid = 1; s->pps[id].sps = sid; }
}
/* first slice of the picture: POC (type 0), else decode order */
static void parse_slice(sess_t *s, const uint8_t *r, size_t n) {
    br_t b = { r, n, 8 }; int idr = (r[0] & 0x1f) == 5, ref = (r[0] >> 5) & 3; uint32_t first, st, pid; sps_t *p;
    first = ue(&b); st = ue(&b) % 5; pid = ue(&b);
    if (first != 0 || s->cur_valid) return;
    s->cur_valid = 1; s->cur_type = st == 2 || st == 4 ? 0 : st == 1 ? 2 : 1;   /* IVIDEO_I/P/B_FRAME */
    if (idr) { s->prev_msb = s->prev_lsb = 0; s->epoch++; s->dorder = 0; }
    if (pid >= 256 || !s->pps[pid].valid || !(p = &s->sps[s->pps[pid].sps])->valid) { s->cur_poc = s->dorder++ * 2; return; }
    s->depth = p->reorder;
    if (p->sep_plane) rb(&b, 2);
    rb(&b, p->log2_fn);
    if (!p->frame_mbs_only && rb(&b, 1)) rb(&b, 1);
    if (idr) ue(&b);
    if (p->poc_type == 0) {
        int max = 1 << p->log2_poc, lsb = rb(&b, p->log2_poc), msb;
        if (lsb < s->prev_lsb && s->prev_lsb - lsb >= max / 2) msb = s->prev_msb + max;
        else if (lsb > s->prev_lsb && lsb - s->prev_lsb > max / 2) msb = s->prev_msb - max;
        else msb = s->prev_msb;
        s->cur_poc = msb + lsb;
        if (ref) { s->prev_msb = msb; s->prev_lsb = lsb; }
        s->dorder++;
    } else s->cur_poc = s->dorder++ * 2;   /* types 1/2: output order == decode order here */
}
static void scan_au(sess_t *s, const uint8_t *d, size_t n) {
    size_t i = 0; static uint8_t tmp[512];
    s->cur_valid = 0;
    while (i + 3 < n) {
        size_t st, e; int t;
        if (!(d[i] == 0 && d[i + 1] == 0 && d[i + 2] == 1)) { i++; continue; }
        st = i + 3; e = st; while (e + 2 < n && !(d[e] == 0 && d[e + 1] == 0 && (d[e + 2] == 1 || (d[e + 2] == 0 && e + 3 < n && d[e + 3] == 1)))) e++;
        if (e + 2 >= n) e = n;
        t = d[st] & 0x1f;
        if (t == 7 || t == 8 || t == 1 || t == 5) {
            size_t k = unescape(d + st, e - st, tmp, sizeof tmp);
            if (t == 7) parse_sps(s, tmp, k); else if (t == 8) parse_pps(s, tmp, k); else parse_slice(s, tmp, k);
        }
        i = e;
    }
}

static void on_frame(void *user, int64_t tag, const uint8_t *y, int ys, const uint8_t *uv, int uvs, int w, int h) {
    sess_t *s = (sess_t *)user; pic_t *p; int r, m = (int)(tag & 63);
    if (s->nq >= QMAX) { fprintf(stderr, "[vdec] reorder queue full\n"); return; }
    w &= ~1;
    p = &s->q[s->nq++]; p->w = w; p->h = h; p->type = s->meta[m].type;
    p->poc = s->meta[m].poc; p->key_hi = s->meta[m].epoch;
    p->nv12 = malloc((size_t)w * h + (size_t)w * ((h + 1) / 2));
    for (r = 0; r < h; r++) memcpy(p->nv12 + (size_t)r * w, y + (size_t)r * ys, w);
    for (r = 0; r < (h + 1) / 2; r++) memcpy(p->nv12 + (size_t)w * h + (size_t)r * w, uv + (size_t)r * uvs, w);
}
/* pop the picture that comes first in display order into the reply */
static uint32_t pop(sess_t *s, uint32_t *rep, uint32_t cap) {
    int i, best = 0; pic_t p; size_t sz;
    for (i = 1; i < s->nq; i++)
        if (s->q[i].key_hi < s->q[best].key_hi || (s->q[i].key_hi == s->q[best].key_hi && s->q[i].poc < s->q[best].poc)) best = i;
    p = s->q[best]; memmove(&s->q[best], &s->q[best + 1], (s->nq - best - 1) * sizeof(pic_t)); s->nq--;
    sz = (size_t)p.w * p.h + (size_t)p.w * ((p.h + 1) / 2);
    if (VDEC_HDR_WORDS * 4 + sz > cap) { free(p.nv12); rep[0] = (uint32_t)-2; return VDEC_HDR_WORDS * 4; }
    rep[0] = 0; rep[1] = p.w; rep[2] = p.h; rep[3] = (uint32_t)p.poc; rep[4] = p.type; rep[5] = s->nq;
    memcpy(rep + VDEC_HDR_WORDS, p.nv12, sz); free(p.nv12);
    return VDEC_HDR_WORDS * 4 + (uint32_t)sz;
}
static sess_t *find(uint32_t id, int create) {
    int i, fr = -1;
    for (i = 0; i < 16; i++) { if (S[i] && S[i]->id == id) return S[i]; if (!S[i] && fr < 0) fr = i; }
    if (!create || fr < 0) return 0;
    S[fr] = calloc(1, sizeof(sess_t)); S[fr]->id = id; S[fr]->depth = 4;
    return S[fr];
}
static void drop(sess_t *s) { int i; for (i = 0; i < s->nq; i++) free(s->q[i].nv12); s->nq = 0; }

uint32_t vdec_op(const uint32_t *a, uint32_t n, uint32_t *rep, uint32_t cap) {
    uint32_t cmd = a[0], id = n > 1 ? a[1] : 0, fl = n > 2 ? a[2] : 0, nb = n > 3 ? a[3] : 0; sess_t *s;
    memset(rep, 0, VDEC_HDR_WORDS * 4); rep[0] = 1;
    if (n < 4 || nb > (n - 4) * 4) { rep[0] = (uint32_t)-1; return VDEC_HDR_WORDS * 4; }
    switch (cmd) {
    case VDEC_OPEN:
        if ((s = find(id, 1)) && !s->be) s->be = vdec_backend_open();
        rep[0] = s && s->be ? 0 : (uint32_t)-1;
        fprintf(stderr, "[vdec] open %x via %s: %s\n", id, vdec_backend_name(), rep[0] ? "FAILED" : "ok");
        break;
    case VDEC_DECODE:
        if (!(s = find(id, 0)) || !s->be) { rep[0] = (uint32_t)-1; break; }
        if (nb) {
            int before = s->nq;
            int m = (int)(++s->tag & 63);
            scan_au(s, (const uint8_t *)(a + 4), nb);
            s->meta[m].poc = s->cur_valid ? s->cur_poc : 0; s->meta[m].type = s->cur_type; s->meta[m].epoch = s->epoch;
            if (vdec_backend_decode(s->be, (const uint8_t *)(a + 4), nb, s->tag, on_frame, s) < 0) { static int ne; if (ne++ < 8) fprintf(stderr, "[vdec] decode error (%u bytes)\n", nb); }
            { static int nl; if (nl++ < 12) fprintf(stderr, "[vdec] au %u bytes type %d poc %d -> %d queued\n", nb, s->cur_type, s->cur_poc, s->nq - before); }
        }
        else if (fl & VDEC_F_FLUSH) vdec_backend_decode(s->be, NULL, 0, 0, on_frame, s);   /* end of stream: drain */
        if (s->nq && ((fl & VDEC_F_FLUSH) || s->nq > s->depth)) return pop(s, rep, cap);
        rep[5] = s->nq;
        break;
    case VDEC_RESET:
        if ((s = find(id, 0))) { drop(s); s->prev_msb = s->prev_lsb = 0; }
        rep[0] = 0; break;
    case VDEC_CLOSE:
        if ((s = find(id, 0))) { int i; drop(s); if (s->be) vdec_backend_close(s->be); for (i = 0; i < 16; i++) if (S[i] == s) S[i] = 0; free(s); }
        rep[0] = 0; break;
    }
    return VDEC_HDR_WORDS * 4;
}
