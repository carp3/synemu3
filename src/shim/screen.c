/* SPDX-License-Identifier: GPL-2.0-or-later */
/* synemu3: client-side QNX Screen replacement (no screen server, no GPU).
 * One fake display (size: scr.h); windows/pixmaps/buffers are plain guest memory.
 * GL rendering to windows goes through EGL (egl.c) to the host renderer. */
#include "scr.h"

extern int snprintf(char *, unsigned long, const char *, ...);
extern int getpid(void);
extern int usleep(unsigned);

static void L(const char *s, u32 a, u32 b, u32 c) { gb_logv(s, a, b, c); }
static int trace = 1;           /* log first calls of each kind */
#define T(s, a, b, c) do { if (trace) L(s, (u32)(a), (u32)(b), (u32)(c)); } while (0)

static void send_raster(struct sobj *o, struct sobj *b);
extern void *mmap(void *, unsigned long, int, int, int, long); extern int mem_offset64(const void *, int, unsigned, long long *, unsigned *);
static sobj_t *newobj(u32 k) { sobj_t *o = (sobj_t *)calloc(1, sizeof(sobj_t)); o->kind = k; return o; }

/* number of ints a property carries (QNX writes exactly this many) */
static u32 pcount(u32 pn) {
    switch (pn) {
    case P_BUFFER_SIZE: case P_POSITION: case P_SIZE: case P_SOURCE_POSITION: case P_SOURCE_SIZE:
    case P_NATIVE_RESOLUTION: case P_PHYSICAL_SIZE: case 68: case 72: case 74: case 75: case 91: case 92:
    case 121: case 122: case P_DPI:
        return 2;
    case 33: return 3;          /* PLANAR_OFFSETS */
    default: return 1;
    }
}

/* formats the "display" accepts (screen_writer picks the decoder output format from this list) */
static const s32 dfmts[] = { FMT_RGBA8888, 9 /* RGBX8888 */, 6 /* RGB565 */, FMT_NV12, 14 /* UYVY */, 15 /* YUY2 */ };
#define NDFMT (sizeof dfmts / sizeof dfmts[0])
static sobj_t *g_disp;
const volatile u32 synemu_panel[4] = { 0x4e594553u, 0x4c4e5055u, 800, 480 };      /* "SEYNUPNL", width, height (scr.h) */
sobj_t *scr_display(void) {
    if (!g_disp) {
        sobj_t *d = g_disp = newobj(K_DISP);
#define SETD(p, a, b) do { d->iv[p][0] = (a); d->iv[p][1] = (b); d->set[p] = 1; } while (0)
        SETD(P_SIZE, DISP_W, DISP_H); SETD(P_NATIVE_RESOLUTION, DISP_W, DISP_H);
        SETD(P_PHYSICAL_SIZE, 174, 104);           /* 8" 5:3 panel, mm */
        SETD(P_TYPE, 0x7660, 0);                   /* SCREEN_DISPLAY_TYPE_INTERNAL */
        SETD(P_ATTACHED, 1, 0); SETD(P_DETACHABLE, 0, 0); SETD(P_ROTATION, 0, 0);
        SETD(P_DPI, 150, 150); SETD(P_FORMAT_COUNT, NDFMT, 0); SETD(P_MODE_COUNT, 1, 0);
        SETD(P_ID, 2, 0); SETD(P_KEEP_AWAKES, 0, 0); SETD(P_IDLE_STATE, 1, 0);
        SETD(P_POWER_MODE, 0x7683, 0);            /* SCREEN_POWER_MODE_ON */
        SETD(P_OBJECT_TYPE, 3, 0);
        memcpy(d->name, "synemu3-display", 17);
    }
    return g_disp;
}

void scr_win_size(sobj_t *w, u32 *pw, u32 *ph) {
    u32 x = DISP_W, y = DISP_H;
    if (w && w->set[P_BUFFER_SIZE]) { x = w->iv[P_BUFFER_SIZE][0]; y = w->iv[P_BUFFER_SIZE][1]; }
    else if (w && w->set[P_SIZE]) { x = w->iv[P_SIZE][0]; y = w->iv[P_SIZE][1]; }
    *pw = x ? x : DISP_W; *ph = y ? y : DISP_H;
}

static int geti(sobj_t *o, u32 pn, s32 *out) {
    u32 i, n = pcount(pn);
    if (!o || !out) return -1;
    for (i = 0; i < n; i++) out[i] = (pn < NPROP && o->set[pn]) ? o->iv[pn][i] : 0;
    return 0;
}
static int seti(sobj_t *o, u32 pn, const s32 *v) {
    u32 i, n = pcount(pn);
    if (!o || !v || pn >= NPROP) return 0;
    for (i = 0; i < n; i++) o->iv[pn][i] = v[i];
    o->set[pn] = 1;
    return 0;
}
static int getcv(sobj_t *o, u32 pn, s32 len, char *out) {
    const char *s = "";
    if (len <= 0 || !out) return 0;
    if (pn == P_ID_STRING || pn == P_GROUP || pn == P_NAME) s = o && o->name[0] ? o->name : "";
    if (pn == P_GROUP && o && o->kind == K_WIN && o->owner) s = o->owner->name;
    { u32 l = strlen(s); if (l >= (u32)len) l = len - 1; memcpy(out, s, l); out[l] = 0; }
    return 0;
}
static int setcv(sobj_t *o, u32 pn, s32 len, const char *v) {
    if (o && v && (pn == P_ID_STRING || pn == P_NAME)) {
        u32 l = len > 0 ? (u32)len : strlen(v); if (l > 63) l = 63; memcpy(o->name, v, l); o->name[l] = 0;
    }
    return 0;
}

/* ---------------- buffers ---------------- */
static sobj_t *alloc_buffer(u32 w, u32 h, u32 fmt, u32 want_stride) {
    sobj_t *b = newobj(K_BUF);
    u32 yuv = fmt == 14 || fmt == 15;   /* UYVY / YUY2: 2 bytes a pixel */
    u32 stride = yuv ? (w * 2 + 31) & ~31u : (w * 4 + 63) & ~63u, size = stride * h;
    if (want_stride >= w * (fmt == FMT_NV12 ? 1 : yuv ? 2 : 4)) { stride = want_stride; size = stride * h; }   /* client-set SCREEN_PROPERTY_STRIDE */
    if (fmt == FMT_NV12) {      /* luma plane then interleaved CbCr, same stride (OMAP Screen: 128-aligned) */
        if (want_stride < w) stride = (w + 127) & ~127u;
        size = stride * h + stride * ((h + 1) / 2);
        b->iv[P_PLANAR_OFFSETS][0] = 0; b->iv[P_PLANAR_OFFSETS][1] = stride * h; b->iv[P_PLANAR_OFFSETS][2] = stride * h;
        b->set[P_PLANAR_OFFSETS] = 1;
    }
    b->mem = 0;
    if (yuv) {   /* camera window (SS_RVC): the ISS capture DMA writes into it by physical address, so like the real
                  * Screen give it physically contiguous memory (MAP_PHYS | MAP_ANON) and its real address */
        void *m = mmap(0, size + 64, 0x300 /* PROT_READ|PROT_WRITE */, 0x10000 | 0x80000 | 1 /* MAP_PHYS|MAP_ANON|MAP_SHARED */, -1, 0);
        if (m != (void *)-1) { b->mem = m; b->contig = 1; }
    }
    if (!b->mem) b->mem = calloc(1, size + 64);
    b->iv[P_BUFFER_SIZE][0] = w; b->iv[P_BUFFER_SIZE][1] = h; b->set[P_BUFFER_SIZE] = 1;
    b->iv[P_STRIDE][0] = stride; b->set[P_STRIDE] = 1;
    b->iv[P_FORMAT][0] = fmt ? fmt : FMT_RGBA8888; b->set[P_FORMAT] = 1;
    b->iv[P_PHYS_CONTIG][0] = 1; b->set[P_PHYS_CONTIG] = 1;
    /* no real physical memory; same fake non-TILER window as libmemmgr's TilerMem_VirtToPhys */
    b->iv[P_PHYSICAL_ADDRESS][0] = 0x78000000u | ((u32)b->mem & 0x07ffffffu); b->set[P_PHYSICAL_ADDRESS] = 1;
    if (b->contig) { long long off = 0; unsigned cl = 0;
        if (mem_offset64(b->mem, -1, size, &off, &cl) == 0) b->iv[P_PHYSICAL_ADDRESS][0] = (u32)off;
        L("contig buffer", (u32)b->mem, b->iv[P_PHYSICAL_ADDRESS][0], size); }
    b->pv[P_POINTER] = b->mem;
    {   /* SCREEN_PROPERTY_NATIVE_IMAGE: OMAP Screen's per-buffer descriptor. screen_writer adds the words at
         * +0x20 and +0x24 to get the buffer's physical address (it crashed on NULL); keep it consistent with
         * PHYSICAL_ADDRESS. Other fields unknown, left zero. */
        u32 *ni = (u32 *)calloc(1, 128);
        ni[0x20 / 4] = (u32)b->iv[P_PHYSICAL_ADDRESS][0]; ni[0x24 / 4] = 0;
        b->pv[P_NATIVE_IMAGE] = ni;
    }
    return b;
}
static void make_buffers(sobj_t *o, u32 n) {
    u32 i, w, h, fmt = o->set[P_FORMAT] ? o->iv[P_FORMAT][0] : FMT_RGBA8888;
    if (n > NBUF) n = NBUF;
    if (n < 1) n = 1;
    scr_win_size(o, &w, &h);
    for (i = 0; i < o->nbuf; i++) if (o->bufs[i]) { free(o->bufs[i]->mem); free(o->bufs[i]); o->bufs[i] = 0; }
    for (i = 0; i < n; i++) { o->bufs[i] = alloc_buffer(w, h, fmt, o->set[P_STRIDE] ? o->iv[P_STRIDE][0] : 0); o->bufs[i]->owner = o; }
    o->nbuf = n; o->front = 0;
    o->iv[P_BUFFER_COUNT][0] = n; o->set[P_BUFFER_COUNT] = 1;
    o->iv[P_RENDER_BUFFER_COUNT][0] = n; o->set[P_RENDER_BUFFER_COUNT] = 1;
}

int screen_create_buffer(void **pb) { *pb = newobj(K_BUF); T("screen_create_buffer", *pb, 0, 0); return 0; }
int screen_destroy_buffer(void *b) { return 0; }
int screen_get_buffer_property_iv(void *b, u32 pn, s32 *v) { return geti((sobj_t *)b, pn, v); }
int screen_set_buffer_property_iv(void *b, u32 pn, const s32 *v) { return seti((sobj_t *)b, pn, v); }
int screen_get_buffer_property_pv(void *b, u32 pn, void **v) { sobj_t *o = (sobj_t *)b; *v = (o && pn < NPROP) ? o->pv[pn] : 0; return 0; }
int screen_set_buffer_property_pv(void *b, u32 pn, void *const *v) { sobj_t *o = (sobj_t *)b; if (o && pn < NPROP) o->pv[pn] = v[0]; return 0; }
int screen_get_buffer_property_llv(void *b, u32 pn, long long *v) { s32 t[4] = {0}; geti((sobj_t *)b, pn, t); v[0] = t[0]; return 0; }
int screen_set_buffer_property_llv(void *b, u32 pn, const long long *v) { s32 t = (s32)v[0]; return seti((sobj_t *)b, pn, &t); }
int screen_get_buffer_property_cv(void *b, u32 pn, s32 len, char *v) { return getcv((sobj_t *)b, pn, len, v); }
int screen_set_buffer_property_cv(void *b, u32 pn, s32 len, const char *v) { return setcv((sobj_t *)b, pn, len, v); }

/* ---------------- context ---------------- */
int screen_create_context(void **pc, int flags) {
    sobj_t *c = newobj(K_CTX);
    c->iv[P_DISPLAY_COUNT][0] = 1; c->set[P_DISPLAY_COUNT] = 1;
    c->iv[P_IDLE_STATE][0] = 0; c->set[P_IDLE_STATE] = 1;
    c->iv[P_TYPE][0] = flags; c->set[P_TYPE] = 1;
    *pc = c; scr_display();
    L("screen_create_context", (u32)c, flags, getpid());
    return 0;
}
int screen_destroy_context(void *c) { return 0; }
int screen_get_context_property_iv(void *c, u32 pn, s32 *v) { return geti((sobj_t *)c, pn, v); }
int screen_set_context_property_iv(void *c, u32 pn, const s32 *v) { return seti((sobj_t *)c, pn, v); }
int screen_get_context_property_pv(void *c, u32 pn, void **v) {
    if (pn == P_DISPLAYS) { v[0] = scr_display(); return 0; }
    v[0] = 0; return 0;
}
int screen_set_context_property_pv(void *c, u32 pn, void *const *v) { return 0; }
int screen_get_context_property_cv(void *c, u32 pn, s32 len, char *v) { return getcv((sobj_t *)c, pn, len, v); }
int screen_set_context_property_cv(void *c, u32 pn, s32 len, const char *v) { return 0; }
int screen_flush_context(void *c, int flags) { return 0; }

/* ---------------- display ---------------- */
int screen_get_display_property_iv(void *d, u32 pn, s32 *v) {
    if (pn == P_FORMATS) { memcpy(v, dfmts, sizeof dfmts); return 0; }
    return geti(d ? (sobj_t *)d : scr_display(), pn, v);
}
int screen_set_display_property_iv(void *d, u32 pn, const s32 *v) { T("screen_set_display_property_iv", pn, v ? v[0] : 0, 0); return 0; }
int screen_get_display_property_pv(void *d, u32 pn, void **v) { v[0] = 0; T("screen_get_display_property_pv", pn, 0, 0); return 0; }
int screen_set_display_property_pv(void *d, u32 pn, void *const *v) { return 0; }
int screen_get_display_property_cv(void *d, u32 pn, s32 len, char *v) { return getcv(scr_display(), pn, len, v); }
int screen_get_display_property_llv(void *d, u32 pn, long long *v) { s32 t[4] = {0}; geti(scr_display(), pn, t); v[0] = t[0]; return 0; }
typedef struct { u32 width, height, refresh, interlaced, aspect_ratio[2], flags, index, reserved[6]; } dmode_t;
int screen_get_display_modes(void *d, int max, dmode_t *m) {
    if (max < 1 || !m) return 0;
    memset(m, 0, sizeof(*m)); m->width = DISP_W; m->height = DISP_H; m->refresh = 60; m->aspect_ratio[0] = DISP_W > 800 ? 8 : 5; m->aspect_ratio[1] = DISP_W > 800 ? 5 : DISP_H > 480 ? 8 : 3;
    return 1;
}
int screen_wait_vsync(void *d) { usleep(16000); return 0; }
int screen_read_display(void *d, void *buf, int count, const int *rects, int flags) { T("screen_read_display", buf, count, 0); return 0; }
int screen_get_device_property_pv(void *d, u32 pn, void **v) { v[0] = 0; return 0; }
int screen_get_device_property_iv(void *d, u32 pn, s32 *v) { return geti((sobj_t *)d, pn, v); }


/* ---------------- cross-process window registry ----------------
 * Real Screen tells window-manager contexts (SS_PLM) about every client window through
 * CREATE / PROPERTY / CLOSE events. Our Screen is per-process, so windows are published in a
 * guest POSIX shm table and manager contexts turn table changes into events on local proxies. */
extern int shm_open(const char *, int, int); extern int ftruncate(int, long);
extern int fchmod(int, int);
#define NWIN 64
typedef struct { u32 used, gen, closed; s32 pid; u32 handle; s32 visible, zorder, type; char id[64]; s32 x, y, w, h; char grp[64]; } swin_t;
/* touch from the host, routed to the process owning the window under the finger */
typedef struct { u32 seq; s32 pid; u32 handle; s32 type, x, y, wx, wy; } tev_t;
#define NTEV 64
typedef struct { volatile int lock; u32 seq; swin_t w[NWIN]; u32 tseq; tev_t tev[NTEV]; s32 cap_slot; } wtab_t;
static wtab_t *WT; static int wt_tried;
static wtab_t *wt(void) {
    int fd;
    if (WT || wt_tried) return WT;
    wt_tried = 1;
    fd = shm_open("/synemu3_screen", 0x102 /* O_RDWR|O_CREAT */, 0666);
    if (fd < 0) return 0;
    fchmod(fd, 0666); ftruncate(fd, sizeof(wtab_t));
    WT = (wtab_t *)mmap(0, sizeof(wtab_t), 0x300 /* PROT_READ|PROT_WRITE */, 1 /* MAP_SHARED */, fd, 0);
    close(fd);
    if ((int)WT == -1) WT = 0;
    return WT;
}
/* The lock holds its owner's process id. A program that was ended while it had the lock never gives it back, and then every
   program that draws would wait forever, the car's screens too: the next one takes it over */
static void wt_lock(wtab_t *t) {
    int n = 0, me = getpid(), o;
    for (;;) {
        o = 0;
        if (__atomic_compare_exchange_n(&t->lock, &o, me, 0, __ATOMIC_ACQUIRE, __ATOMIC_RELAXED)) return;
        if (++n <= 4) { sched_yield(); continue; }
        usleep(200);
        if ((n & 511) == 0 && o != me && kill(o, 0) != 0 && *__get_errno_ptr() == 3 /* ESRCH */ &&
            __atomic_compare_exchange_n(&t->lock, &o, me, 0, __ATOMIC_ACQUIRE, __ATOMIC_RELAXED)) { L("window table: its owner has ended", o, 0, 0); return; }
    }
}
static void wt_unlock(wtab_t *t) { __atomic_store_n(&t->lock, 0, __ATOMIC_RELEASE); }
/* publish (or update) one of our windows */
static void wt_publish(sobj_t *o, int closing) {
    wtab_t *t = wt(); swin_t *s; u32 i;
    if (!t || !o || o->kind != K_WIN || o->remote) return;
    wt_lock(t);
    if (!o->slot && !closing) {
        for (i = 0; i < NWIN; i++) if (!t->w[i].used || (t->w[i].closed && t->w[i].pid == getpid())) break;
        if (i == NWIN) for (i = 0; i < NWIN; i++) if (t->w[i].closed) break;   /* reuse any closed slot */
        if (i < NWIN) { memset(&t->w[i], 0, sizeof(swin_t)); t->w[i].used = 1; o->slot = i + 1; }
    }
    if (o->slot) {
        s = &t->w[o->slot - 1];
        s->pid = getpid(); s->handle = (u32)o; s->closed = closing;
        s->visible = o->iv[P_VISIBLE][0]; s->zorder = o->iv[P_ZORDER][0]; s->type = o->iv[P_TYPE][0];
        s->x = o->iv[P_POSITION][0]; s->y = o->iv[P_POSITION][1];
        s->w = o->set[P_SIZE] ? o->iv[P_SIZE][0] : DISP_W; s->h = o->set[P_SIZE] ? o->iv[P_SIZE][1] : DISP_H;
        memcpy(s->id, o->name, 64); memcpy(s->grp, o->grp, 64);
        s->gen = ++t->seq;
        if (closing) o->slot = 0;
    }
    wt_unlock(t);
}
/* Window groups created in this process. Besides window-manager contexts, a group owner gets CREATE/PROPERTY/
   CLOSE events for other processes' windows that join its group (ANI_QuickAnimationPlayer waits for the
   CREATE of mm-renderer's video window in its "wingrp" before it starts playback). */
static sobj_t *groups[32]; static u32 ngroups;
static int my_group(const char *g) {
    u32 i; if (!g[0]) return 0;
    for (i = 0; i < ngroups; i++) if (!strncmp(groups[i]->name, g, 64)) return 1;
    return 0;
}
/* A process that crashed never closed its windows: do it for it, as the real Screen does. Otherwise its last picture stays
   on the display and takes the touches. The window manager calls this every two seconds or so. */
static void wt_reap(wtab_t *t) {
    u32 i, found = 0;
    for (i = 0; i < NWIN; i++) {
        swin_t *s = &t->w[i]; s32 pid = s->pid;
        if (!s->used || s->closed || pid <= 0 || kill(pid, 0) == 0 || *__get_errno_ptr() != 3 /* ESRCH */) continue;
        wt_lock(t);
        if (s->used && !s->closed && s->pid == pid) {
            s->closed = 1; s->visible = 0; s->gen = ++t->seq; found++;
            if (t->cap_slot == (s32)i + 1) t->cap_slot = 0;
        }
        wt_unlock(t);
        L("window of an ended process", i, pid, 0);
    }
    if (found) { gb_lock(); gb_reap(); gb_unlock(); }              /* and its picture */
}
/* per manager context: what it has already been told about each slot */
typedef struct { u32 gen[NWIN]; sobj_t *proxy[NWIN]; u8 announced[NWIN]; } wmstate_t;
static int wm_next_event(sobj_t *ctx, sobj_t *e) {
    wtab_t *t = wt(); wmstate_t *m; u32 i; swin_t s;
    int manager = ctx && (ctx->iv[P_TYPE][0] & 1);                    /* SCREEN_WINDOW_MANAGER_CONTEXT */
    if (!t || !ctx || (!manager && !ngroups)) return 0;
    if (manager) { static u32 calls; if (!(++calls % 100)) wt_reap(t); }
    if (!ctx->mem) ctx->mem = calloc(1, sizeof(wmstate_t));
    m = (wmstate_t *)ctx->mem;
    for (i = 0; i < NWIN; i++) {
        if (!t->w[i].used || t->w[i].gen == m->gen[i]) continue;
        wt_lock(t); s = t->w[i]; wt_unlock(t);
        if (s.pid == getpid()) { m->gen[i] = s.gen; continue; }        /* our own windows */
        if (!manager && !my_group(s.grp) && !m->proxy[i]) { m->gen[i] = s.gen; continue; }
        memset(e->iv, 0, sizeof(e->iv)); memset(e->set, 0, sizeof(e->set)); memset(e->pv, 0, sizeof(e->pv));
        e->set[P_TYPE] = 1;
        if (s.closed) {
            m->gen[i] = s.gen;
            if (!m->proxy[i]) continue;
            e->iv[P_TYPE][0] = 3; e->pv[P_WINDOW] = m->proxy[i];       /* SCREEN_EVENT_CLOSE */
            m->proxy[i]->iv[P_VISIBLE][0] = 0; m->proxy[i] = 0; m->announced[i] = 0;
            L("wm CLOSE", i, s.pid, 0); gb_log(s.id);
            return 1;
        }
        if (!m->proxy[i] || m->proxy[i]->iv[P_OWNER_PID][0] != s.pid) {
            sobj_t *p = newobj(K_WIN); p->remote = i + 1; m->proxy[i] = p; m->announced[i] = 0;
        }
        { sobj_t *p = m->proxy[i];
          p->iv[P_OWNER_PID][0] = s.pid; p->set[P_OWNER_PID] = 1;
          p->iv[P_TYPE][0] = s.type; p->set[P_TYPE] = 1;
          memcpy(p->name, s.id, 64); p->pv[P_DISPLAY] = scr_display(); p->pv[P_CONTEXT] = ctx;
          e->pv[P_WINDOW] = p;
          if (!m->announced[i]) {                                     /* SCREEN_EVENT_CREATE first */
              m->announced[i] = 1; e->iv[P_TYPE][0] = 1;
              L("wm CREATE", i, s.pid, 0); gb_log(s.id);
              return 1;
          }
          m->gen[i] = s.gen;
          e->iv[P_TYPE][0] = 2; e->iv[P_NAME][0] = P_ID_STRING; e->set[P_NAME] = 1;  /* SCREEN_EVENT_PROPERTY */
          L("wm PROPERTY", i, s.pid, 0); gb_log(s.id);
          return 1;
        }
    }
    return 0;
}
/* where and how a window is shown, for the host compositor (GL windows): the window manager (SS_PLM) changes
   visibility / zorder through its proxies, which land in the table */
void scr_win_geom(sobj_t *o, s32 *g) {
    wtab_t *t = wt();
    g[0] = o->set[P_POSITION] ? o->iv[P_POSITION][0] : 0; g[1] = o->set[P_POSITION] ? o->iv[P_POSITION][1] : 0;
    g[2] = o->set[P_ZORDER] ? o->iv[P_ZORDER][0] : 0; g[3] = o->set[P_VISIBLE] ? o->iv[P_VISIBLE][0] : 1;
    g[4] = o->set[P_GLOBAL_ALPHA] ? o->iv[P_GLOBAL_ALPHA][0] : 255;
    /* An opaque window (format RGBX8888, or transparency NONE) hides what is below it whatever its pixels' alpha:
       games ported from Direct3D leave junk there. Sent as bit 8 of the global alpha (older hosts clamp it away). */
    if ((o->set[P_FORMAT] && o->iv[P_FORMAT][0] == 9) || (o->set[P_TRANSPARENCY] && o->iv[P_TRANSPARENCY][0] == 4))
        g[4] |= 0x100;
    if (t && o->slot) { swin_t *s = &t->w[o->slot - 1]; g[2] = s->zorder; g[3] = s->visible; }
}
/* the manager changed a property of a proxy: record it in the table */
static void wt_remote_set(sobj_t *p, u32 pn) {
    wtab_t *t = wt(); swin_t *s;
    if (!t || !p->remote) return;
    s = &t->w[p->remote - 1];
    if (pn == P_VISIBLE) s->visible = p->iv[P_VISIBLE][0];
    if (pn == P_ZORDER) s->zorder = p->iv[P_ZORDER][0];
}


/* ---------------- touch ----------------
 * glhost queues 200/201/202 = down/move/up (display pixels). Whichever process polls first moves
 * them into the shared table, addressed to the topmost visible window under the finger at touch
 * down (that window keeps the "capture" until release, like a real touch screen). */
#define P_TOUCH_ID 73
#define P_TOUCH_PRESSURE 77
static u32 t_last;          /* last touch seq delivered to this process */
static u32 t_polled;        /* usleep-free rate limit for host polls */
static int topmost_at(wtab_t *t, s32 x, s32 y) {
    int i, best = -1;
    for (i = 0; i < NWIN; i++) {
        swin_t *s = &t->w[i];
        if (!s->used || s->closed || !s->visible) continue;
        if (x < s->x || y < s->y || x >= s->x + (s->w ? s->w : DISP_W) || y >= s->y + (s->h ? s->h : DISP_H)) continue;
        if (best < 0 || s->zorder >= t->w[best].zorder) best = i;
    }
    return best;
}
/* The touch controller's driver (devi-synaptics-controller and the other devi-* in /sbin, started by disp_rsrmgr)
 * also sends every touch to HMI_AL through the POSIX queue /HMI_SERVICE: 40 bytes, priority 16 (decoded from the
 * driver): u32 0, s16 x, s16 y, u32 0, u32 state (4 down, 8 move, 2 up), 16 zero bytes, u32 finger, u16 raw x, u16 raw y.
 * HMI_AL drives the HMI with these (fordhmi took Screen touches as well, so both at once pressed buttons twice) and
 * hands them to the phone projection (Android Auto: MM_ProjectionService -> MM_GalService), which reads no Screen
 * events: with Screen touches only, Android Auto ignored every tap. */
extern void *dlopen(const char *, int), *dlsym(void *, const char *);   /* the queue is libmq's (/dev/mq); libc's functions of the same names look elsewhere */
/* Like the car's touch driver (devi-synaptics-controller, controller_send_pasa_touch): 40 bytes per finger and change. Byte 4 and 36: x,
 * 6 and 38: y, 12: 4 press, 8 move, 2 release, 32: which finger (0 to 9), all else 0; priority 16. The driver sends nothing to Screen,
 * and the car's graphics.conf loads no touch module: every program that wants touches there reads the queue. */
static void touch_to_hmi(s32 ty, s32 x, s32 y, u32 finger) {
    static int q = -1; u8 m[40];
    static int (*mq_open)(const char *, int, ...), (*mq_send)(int, const char *, u32, u32);
    if (!mq_send) { void *l = dlopen("libmq.so.1", 1); if (!l) return; mq_open = dlsym(l, "mq_open"); mq_send = dlsym(l, "mq_send"); if (!mq_open || !mq_send) { mq_send = 0; return; } }
    if (q < 0) q = mq_open("/HMI_SERVICE", 0x81 /* O_WRONLY | O_NONBLOCK */);   /* HMI_AL creates it */
    if (q < 0) return;
    memset(m, 0, sizeof(m));
    m[4] = x; m[5] = x >> 8; m[6] = y; m[7] = y >> 8;
    m[12] = ty == 200 ? 4 : ty == 201 ? 8 : 2;
    m[32] = finger < 10 ? finger : 0;
    m[36] = x; m[37] = x >> 8; m[38] = y; m[39] = y >> 8;
    mq_send(q, (const char *)m, sizeof(m), 16);
}
/* The emulator's own addition: a stroke of the first finger that starts on a program's own window (not on the SYNC HMI's) also goes to
 * that window as Screen events, which many programs for the unit read (synkit3, Qt). The HMI gets the queue only: with both it
 * pressed buttons twice and some stayed pressed. */
static void touch_to_window(wtab_t *t, s32 ty, s32 x, s32 y) {
    s32 slot; tev_t *q;
    if (ty == 200 || t->cap_slot <= 0) t->cap_slot = topmost_at(t, x, y) + 1;
    slot = t->cap_slot - 1;
    if (ty == 202) t->cap_slot = 0;
    if (slot < 0 || (t->w[slot].id[0] == 'H' && t->w[slot].id[1] == 'M' && t->w[slot].id[2] == 'I' && t->w[slot].id[3] == '_')) return;
    q = &t->tev[t->tseq % NTEV];
    q->seq = ++t->tseq; q->pid = t->w[slot].pid; q->handle = t->w[slot].handle;
    q->type = 100 + (ty - 200);                    /* SCREEN_EVENT_MTOUCH_TOUCH / MOVE / RELEASE */
    q->x = x; q->y = y; q->wx = x - t->w[slot].x; q->wy = y - t->w[slot].y;
}
static int t_active;                      /* a finger was there just now: look more often, as a panel reports some 100 times a second */
static void touch_poll(void) {
    wtab_t *t = wt(); const u32 *rep; u32 len, i, ev[64 * 4], n;
    if (!t || (!t_active && (t_polled++ & 1))) return;
    wt_lock(t);                      /* over both steps: several processes come here, and the order must stay */
    gb_lock(); gb_put(GB_INPUT, 0); len = gb_call(&rep); n = len / 16; if (n > 64) n = 64; memcpy(ev, rep, n * 16); gb_unlock();
    u32 seen = 0;
    if (n) t_active = 75; else if (t_active) t_active--;
    for (i = 0; i < n; i++) {
        u32 *e = ev + i * 4, f = e[3] < 10 ? e[3] : 0, k;
        if (e[0] < 200 || e[0] > 202) continue;
        if (e[0] == 201) { for (k = i + 1; k < n && !(ev[k * 4 + 3] == e[3] && ev[k * 4] >= 200 && ev[k * 4] <= 202); k++) { } if (k < n && ev[k * 4] == 201) continue; }   /* a panel reports where the finger is now, not where it was in between */
        if (seen >> f & 1) { usleep(4000); seen = 0; }     /* and it scans some 100 times a second: never two reports of one finger at once */
        seen |= 1u << f; touch_to_hmi(e[0], e[1], e[2], f);
        if (!f) touch_to_window(t, e[0], e[1], e[2]);
    }
    wt_unlock(t);
}
static int touch_next_event(sobj_t *e) {
    wtab_t *t = wt(); s32 me = getpid(); u32 s;
    if (!t) return 0;
    if (t_last + NTEV < t->tseq) t_last = t->tseq - NTEV;
    for (s = t_last + 1; s <= t->tseq; s++) {
        tev_t q;
        wt_lock(t); q = t->tev[(s - 1) % NTEV]; wt_unlock(t);
        t_last = s;
        if (q.seq != s || q.pid != me) continue;
        memset(e->iv, 0, sizeof(e->iv)); memset(e->set, 0, sizeof(e->set)); memset(e->pv, 0, sizeof(e->pv));
        e->iv[P_TYPE][0] = q.type; e->set[P_TYPE] = 1;
        e->pv[P_WINDOW] = (void *)q.handle;
        e->iv[P_POSITION][0] = q.x; e->iv[P_POSITION][1] = q.y; e->set[P_POSITION] = 1;
        e->iv[P_SOURCE_POSITION][0] = q.wx; e->iv[P_SOURCE_POSITION][1] = q.wy; e->set[P_SOURCE_POSITION] = 1;
        e->iv[P_SIZE][0] = 1; e->iv[P_SIZE][1] = 1; e->set[P_SIZE] = 1;
        e->iv[P_TOUCH_ID][0] = 0; e->set[P_TOUCH_ID] = 1;
        e->iv[P_TOUCH_PRESSURE][0] = 1; e->set[P_TOUCH_PRESSURE] = 1;
        { static int nl; if (nl++ < 6) L("touch ->", q.type, q.wx, q.wy); }
        return 1;
    }
    return 0;
}

/* ---------------- windows ---------------- */
static int create_win(void **pw, void *ctx, int type) {
    sobj_t *w = newobj(K_WIN); s32 pid = getpid();
    w->iv[P_TYPE][0] = type; w->set[P_TYPE] = 1;
    w->iv[P_FORMAT][0] = FMT_RGBA8888; w->set[P_FORMAT] = 1;
    w->iv[P_SIZE][0] = DISP_W; w->iv[P_SIZE][1] = DISP_H; w->set[P_SIZE] = 1;
    w->iv[P_VISIBLE][0] = 1; w->set[P_VISIBLE] = 1;
    w->iv[P_SWAP_INTERVAL][0] = 1; w->set[P_SWAP_INTERVAL] = 1;
    w->iv[P_GLOBAL_ALPHA][0] = 255; w->set[P_GLOBAL_ALPHA] = 1;
    w->iv[P_OWNER_PID][0] = pid; w->set[P_OWNER_PID] = 1;
    w->pv[P_DISPLAY] = scr_display(); w->pv[P_CONTEXT] = ctx;
    *pw = w; wt_publish(w, 0);
    L("screen_create_window", (u32)w, type, pid);
    return 0;
}
int screen_create_window(void **pw, void *ctx) { return create_win(pw, ctx, 0); }
int screen_create_window_type(void **pw, void *ctx, int type) { return create_win(pw, ctx, type); }
static sobj_t *live_win[4], *live_buf[4];
static void rid_free(sobj_t *o);
int screen_destroy_window(void *w) { sobj_t *o = (sobj_t *)w; u32 i; for (i = 0; i < 4; i++) if (live_win[i] == o) live_win[i] = 0; wt_publish(o, 1); L("screen_destroy_window", (u32)w, 0, 0); if (o && o->posted) { o->iv[P_VISIBLE][0] = 0; o->set[P_VISIBLE] = 1; send_raster(o, 0); o->posted = 0; rid_free(o); } return 0; }
int screen_create_window_buffers(void *w, int n) {
    sobj_t *o = (sobj_t *)w; u32 x, y; make_buffers(o, n); scr_win_size(o, &x, &y);
    L("screen_create_window_buffers", (u32)w, n, (x << 16) | y); return 0;
}
int screen_destroy_window_buffers(void *w) { return 0; }
int screen_share_window_buffers(void *w, void *share) { return 0; }
void scr_raster_update(sobj_t *o);
extern int scr_multi; static void gl_update(sobj_t *o);
int screen_set_window_property_iv(void *w, u32 pn, const s32 *v) {
    sobj_t *o = (sobj_t *)w; seti(o, pn, v);
    if (o && o->remote) {
        wtab_t *t = wt(); wt_remote_set(o, pn); T("wm set", o->remote - 1, pn, v ? v[0] : 0);
        if (t && (pn == P_VISIBLE || pn == P_ZORDER)) {   /* tell the compositor now: the owner may not draw again soon */
            swin_t *sw = &t->w[o->remote - 1]; u32 *p;
            gb_lock(); p = gb_put(GB_WINSTATE, 4); p[0] = (u32)sw->pid; p[1] = (u32)sw->zorder; p[2] = (u32)sw->visible; p[3] = sw->handle;
            gb_flush(); gb_unlock();
        }
        return 0;
    }
    if (pn == P_VISIBLE || pn == P_ZORDER || pn == P_TYPE || pn == P_POSITION || pn == P_SIZE) wt_publish(o, 0);
    if (pn == P_VISIBLE || pn == P_POSITION || pn == P_ZORDER || pn == P_SIZE || pn == P_GLOBAL_ALPHA) { scr_raster_update(o); gl_update(o); }
    if (pn == P_SIZE || pn == P_BUFFER_SIZE || pn == P_USAGE || pn == P_FORMAT || pn == P_ZORDER || pn == P_VISIBLE
        || pn == P_SOURCE_SIZE || pn == P_SOURCE_POSITION || pn == P_POSITION)
        T("screen_set_window_property_iv", pn, v ? v[0] : 0, (v && pcount(pn) > 1) ? v[1] : 0);
    return 0;
}
int screen_get_window_property_iv(void *w, u32 pn, s32 *v) {
    sobj_t *o = (sobj_t *)w;
    if (pn == P_BUFFER_SIZE && o && !o->set[P_BUFFER_SIZE]) { u32 x, y; scr_win_size(o, &x, &y); v[0] = x; v[1] = y; return 0; }
    return geti(o, pn, v);
}
int screen_set_window_property_pv(void *w, u32 pn, void *const *v) { sobj_t *o = (sobj_t *)w; if (o && pn < NPROP) o->pv[pn] = v[0]; return 0; }
int screen_get_window_property_pv(void *w, u32 pn, void **v) {
    sobj_t *o = (sobj_t *)w; u32 i;
    if (!o) return -1;
    if (pn == P_RENDER_BUFFERS) { if (!o->nbuf) make_buffers(o, 1); for (i = 0; i < o->nbuf; i++) v[i] = o->bufs[(o->front + 1 + i) % o->nbuf]; return 0; }
    if (pn == 15 /* FRONT_BUFFER */) { v[0] = o->nbuf ? o->bufs[o->front] : 0; return 0; }
    if (pn == P_DISPLAY) { v[0] = scr_display(); return 0; }
    v[0] = pn < NPROP ? o->pv[pn] : 0; return 0;
}
int screen_set_window_property_cv(void *w, u32 pn, s32 len, const char *v) { setcv((sobj_t *)w, pn, len, v); if (pn == P_ID_STRING) wt_publish((sobj_t *)w, 0); T("screen_set_window_property_cv", pn, len, 0); if (v) gb_log(v); return 0; }
int screen_get_window_property_cv(void *w, u32 pn, s32 len, char *v) { return getcv((sobj_t *)w, pn, len, v); }
int screen_get_window_property_llv(void *w, u32 pn, long long *v) { s32 t[4] = {0}; geti((sobj_t *)w, pn, t); v[0] = t[0]; return 0; }
int screen_set_window_property_llv(void *w, u32 pn, const long long *v) { s32 t = (s32)v[0]; return seti((sobj_t *)w, pn, &t); }
int screen_ref_window(void *w) { return 0; }
int screen_unref_window(void *w) { return 0; }
int screen_read_window(void *w, void *buf, int count, const int *rects, int flags) { T("screen_read_window", w, buf, 0); return 0; }

/* Raster (CPU) windows: send the posted buffer (source viewport) to the host, which composites it
 * over the GL surface at the window's position/size/zorder. */
static u32 nposts;
/* one of several GL windows of this process was moved, shown or hidden: the host must not wait for its next frame */
static void gl_update(sobj_t *o) {
    s32 g[5]; u32 *p; if (!scr_multi || !o || !o->gl) return;
    scr_win_geom(o, g); gb_lock(); p = gb_put(GB_WINSTATE, 7);
    p[0] = (u32)getpid(); p[1] = (u32)g[2]; p[2] = (u32)g[3]; p[3] = (u32)o; p[4] = (u32)g[0]; p[5] = (u32)g[1]; p[6] = (u32)g[4]; gb_flush(); gb_unlock();
}
u32 synemu_video[2];                 /* width and height of the last picture this process decoded (dce.c) */
/* The host has room for 16 raster windows and frees none: a new window takes over the id of a destroyed one */
static u32 old_rid[16], nold;
static void rid_free(sobj_t *o) { gb_lock(); if (o->rid && nold < 16) { old_rid[nold++] = o->rid; o->rid = 0; } gb_unlock(); }
static void send_raster(sobj_t *o, sobj_t *b) {
    u32 *p, bw, bh, stride, fmt, sx = 0, sy = 0, sw, sh, bpp, row, n, maxrows;
    s32 x = 0, y = 0, dw, dh;
    if (!o) return;
    scr_win_size(o, (u32 *)&dw, (u32 *)&dh);
    if (o->set[P_SIZE]) { dw = o->iv[P_SIZE][0]; dh = o->iv[P_SIZE][1]; }
    if (o->set[P_POSITION]) { x = o->iv[P_POSITION][0]; y = o->iv[P_POSITION][1]; }
    if (!b || !b->mem) { bw = bh = stride = 0; fmt = 0; }
    else { bw = b->iv[P_BUFFER_SIZE][0]; bh = b->iv[P_BUFFER_SIZE][1]; stride = b->iv[P_STRIDE][0]; fmt = b->iv[P_FORMAT][0]; }
    sw = bw; sh = bh;
    if (o->set[P_SOURCE_SIZE] && o->iv[P_SOURCE_SIZE][0]) { sw = o->iv[P_SOURCE_SIZE][0]; sh = o->iv[P_SOURCE_SIZE][1]; }
    if (o->set[P_SOURCE_POSITION]) { sx = o->iv[P_SOURCE_POSITION][0]; sy = o->iv[P_SOURCE_POSITION][1]; }
    if (fmt == FMT_NV12 && sw == bw && sh == bh && synemu_video[0] && synemu_video[0] <= bw && synemu_video[1] <= bh) { sw = synemu_video[0]; sh = synemu_video[1]; }
    else if (fmt == FMT_NV12 && sw == bw && sh == bh && o->set[P_SIZE] && dw > 0 && dh > 0 && (u32)dw < bw && (u32)dh < bh) { sw = dw; sh = dh; }
        /* decoder buffers carry padding (896x576 for 800x480 video); the picture is the top-left part, as large as
           the decoder says, else as the window */
    if (sx + sw > bw) sw = bw > sx ? bw - sx : 0;
    if (sy + sh > bh) sh = bh > sy ? bh - sy : 0;
    bpp = (fmt == 6 || fmt == 14 || fmt == 15 || fmt == 2 || fmt == 3 || fmt == 4 || fmt == 5) ? 2 : fmt == 7 ? 3 : fmt == FMT_NV12 ? 1 : 4;
    row = (sw * bpp + 3) & ~3u;
    maxrows = row ? (GB_MAX_PAYLOAD - 4096) / row : 0;
    if (fmt == FMT_NV12) { maxrows = maxrows * 2 / 3; sh &= ~1u; sy &= ~1u; sx &= ~1u; }
    if (sh > maxrows) sh = maxrows;
    n = row * sh;
    if (fmt == FMT_NV12) n += row * (sh / 2);
    gb_lock();
    p = gb_put(GB_RASTER, 13 + n / 4);
    if (!o->rid) o->rid = nold ? old_rid[--nold] : (u32)o;
    p[0] = o->rid; p[1] = x; p[2] = y; p[3] = dw; p[4] = dh; p[5] = sw; p[6] = sh; p[7] = row; p[8] = fmt;
    {   /* z-order and visibility as the window manager set them (SS_PLM shows the camera window through its proxy) */
        s32 g[5]; scr_win_geom(o, g);
        p[9] = g[2]; p[10] = g[3]; o->sum = (u32)g[2] << 1 ^ (u32)g[3];
    }
    p[11] = o->set[P_GLOBAL_ALPHA] ? o->iv[P_GLOBAL_ALPHA][0] : 255; p[12] = n;
    if (n) { u32 r; const u8 *src = (const u8 *)b->mem + sy * stride + sx * bpp; for (r = 0; r < sh; r++) memcpy((u8 *)(p + 13) + r * row, src + r * stride, sw * bpp);
        if (fmt == FMT_NV12) {   /* interleaved CbCr plane at PLANAR_OFFSETS[1] */
            const u8 *uv = (const u8 *)b->mem + (b->set[P_PLANAR_OFFSETS] ? b->iv[P_PLANAR_OFFSETS][1] : stride * bh) + (sy / 2) * stride + sx;
            for (r = 0; r < sh / 2; r++) memcpy((u8 *)(p + 13) + (sh + r) * row, uv + r * stride, sw);
        } }
    gb_flush();                  /* show it now, not with the next GL batch */
    gb_unlock();
}
/* Camera windows: the capture hardware writes the posted buffer without further posts, and the display shows the
 * memory as it is. A thread stands in for that scan-out: it sends such a window again whenever its pixels changed. */
extern int pthread_create(void *, const void *, void *(*)(void *), void *); extern int delay(unsigned);
static sobj_t *live_win[4], *live_buf[4];
static void *live_scan(void *arg) {
    u32 i, k, sum, n, *m;
    for (;;) {
        delay(40);
        for (i = 0; i < 4; i++) {
            sobj_t *o = live_win[i], *b = live_buf[i];
            if (!o || !b || !b->mem) continue;
            {   s32 g[5]; scr_win_geom(o, g);    /* the manager showed or hid it, or changed its z-order */
                if (((u32)g[2] << 1 ^ (u32)g[3]) != o->sum) { send_raster(o, b); continue; } }
            n = b->iv[P_STRIDE][0] * b->iv[P_BUFFER_SIZE][1] / 4; m = (u32 *)b->mem;
            for (k = 0, sum = 0; k < 509; k++) sum = sum * 31 + m[(u32)((unsigned long long)k * n / 509)];
            if (sum != b->sum) { b->sum = sum; send_raster(o, b); }
        }
    }
    return arg;
}
int screen_post_window(void *w, void *buf, int count, const int *dirty, int flags) {
    sobj_t *o = (sobj_t *)w, *b = (sobj_t *)buf; u32 i;
    static int scanning; static u32 tid;
    for (i = 0; o && i < o->nbuf; i++) if (o->bufs[i] == buf) o->front = i;
    if (nposts++ < 8) L("screen_post_window", (u32)w, (u32)buf, o && o->set[P_FORMAT] ? o->iv[P_FORMAT][0] : 0);
    if (o) o->posted = 1;
    if (o && b && b->contig) {
        for (i = 0; i < 4 && live_win[i] && live_win[i] != o; i++) ;
        if (i < 4) { live_buf[i] = b; live_win[i] = o; }
        if (!scanning) { scanning = 1; pthread_create(&tid, 0, live_scan, 0); }
    }
    send_raster(o, b);
    return 0;
}
/* window visibility/geometry changes of an already-posted raster window */
void scr_raster_update(sobj_t *o) { if (o && o->nbuf && o->posted) send_raster(o, 0); }

/* groups */
int screen_create_window_group(void *w, const char *name) {
    sobj_t *g = newobj(K_GRP), *o = (sobj_t *)w; u32 l;
    if (!name || !name[0]) { snprintf(g->name, 64, "grp-%d-%x", getpid(), (u32)w); }
    else { l = strlen(name); if (l > 63) l = 63; memcpy(g->name, name, l); }
    if (ngroups < 32) groups[ngroups++] = g;
    if (o) o->owner = g;
    L("screen_create_window_group", (u32)w, 0, 0); gb_log(g->name);
    return 0;
}
int screen_join_window_group(void *w, const char *name) {
    sobj_t *o = (sobj_t *)w; u32 l = name ? strlen(name) : 0;
    L("screen_join_window_group", (u32)w, 0, 0); if (name) gb_log(name);
    if (o && o->kind == K_WIN) { memset(o->grp, 0, 64); if (l > 63) l = 63; memcpy(o->grp, name, l); wt_publish(o, 0); }
    return 0;
}
int screen_leave_window_group(void *w) { sobj_t *o = (sobj_t *)w; if (o && o->kind == K_WIN) { memset(o->grp, 0, 64); wt_publish(o, 0); } return 0; }
int screen_set_group_property_pv(void *g, u32 pn, void *const *v) { return 0; }
int screen_set_group_property_iv(void *g, u32 pn, const s32 *v) { return 0; }
int screen_get_group_property_cv(void *g, u32 pn, s32 len, char *v) { return getcv((sobj_t *)g, pn, len, v); }

/* ---------------- pixmaps ---------------- */
int screen_create_pixmap(void **pp, void *ctx) { sobj_t *p = newobj(K_PIX); p->iv[P_FORMAT][0] = FMT_RGBA8888; p->set[P_FORMAT] = 1; *pp = p; T("screen_create_pixmap", p, 0, 0); return 0; }
int screen_destroy_pixmap(void *p) { return 0; }
int screen_ref_pixmap(void *p) { return 0; }
int screen_unref_pixmap(void *p) { return 0; }
int screen_create_pixmap_buffer(void *p) { make_buffers((sobj_t *)p, 1); return 0; }
int screen_destroy_pixmap_buffer(void *p) { return 0; }
int screen_attach_pixmap_buffer(void *p, void *b) { sobj_t *o = (sobj_t *)p; o->bufs[0] = (sobj_t *)b; o->nbuf = 1; return 0; }
int screen_set_pixmap_property_iv(void *p, u32 pn, const s32 *v) { return seti((sobj_t *)p, pn, v); }
int screen_get_pixmap_property_iv(void *p, u32 pn, s32 *v) { return geti((sobj_t *)p, pn, v); }
int screen_get_pixmap_property_pv(void *p, u32 pn, void **v) {
    sobj_t *o = (sobj_t *)p;
    if (pn == P_RENDER_BUFFERS) { if (!o->nbuf) make_buffers(o, 1); v[0] = o->bufs[0]; return 0; }
    v[0] = pn < NPROP ? o->pv[pn] : 0; return 0;
}
int screen_set_pixmap_property_pv(void *p, u32 pn, void *const *v) { sobj_t *o = (sobj_t *)p; if (pn < NPROP) o->pv[pn] = v[0]; return 0; }
int screen_set_pixmap_property_cv(void *p, u32 pn, s32 len, const char *v) { return setcv((sobj_t *)p, pn, len, v); }
int screen_get_pixmap_property_cv(void *p, u32 pn, s32 len, char *v) { return getcv((sobj_t *)p, pn, len, v); }

/* ---------------- 2D blits on guest memory ---------------- */
enum { B_END = 0, B_SX, B_SY, B_SW, B_SH, B_DX, B_DY, B_DW, B_DH, B_ALPHA, B_TRANSP, B_SCALE, B_COLOR };
static void battr(const int *a, s32 *v) { if (!a) return; while (a[0] != B_END) { if (a[0] > 0 && a[0] <= B_COLOR) v[a[0]] = a[1]; a += 2; } }
int screen_blit(void *ctx, void *dst, void *src, const int *attribs) {
    sobj_t *d = (sobj_t *)dst, *s = (sobj_t *)src; s32 v[16] = {0}; s32 y, w, h;
    if (!d || !s || !d->mem || !s->mem) return 0;
    v[B_SW] = s->iv[P_BUFFER_SIZE][0]; v[B_SH] = s->iv[P_BUFFER_SIZE][1]; v[B_DW] = -1; v[B_DH] = -1;
    battr(attribs, v);
    w = v[B_SW]; h = v[B_SH];
    if (v[B_DX] + w > d->iv[P_BUFFER_SIZE][0]) w = d->iv[P_BUFFER_SIZE][0] - v[B_DX];
    if (v[B_DY] + h > d->iv[P_BUFFER_SIZE][1]) h = d->iv[P_BUFFER_SIZE][1] - v[B_DY];
    for (y = 0; y < h; y++)                  /* unscaled copy; scaling not needed so far */
        memcpy((u8 *)d->mem + (v[B_DY] + y) * d->iv[P_STRIDE][0] + v[B_DX] * 4,
               (u8 *)s->mem + (v[B_SY] + y) * s->iv[P_STRIDE][0] + v[B_SX] * 4, w > 0 ? w * 4 : 0);
    return 0;
}
int screen_fill(void *ctx, void *dst, const int *attribs) {
    sobj_t *d = (sobj_t *)dst; s32 v[16] = {0}; s32 x, y;
    if (!d || !d->mem) return 0;
    v[B_DW] = d->iv[P_BUFFER_SIZE][0]; v[B_DH] = d->iv[P_BUFFER_SIZE][1];
    battr(attribs, v);
    for (y = v[B_DY]; y < v[B_DY] + v[B_DH] && y < d->iv[P_BUFFER_SIZE][1]; y++) {
        u32 *row = (u32 *)((u8 *)d->mem + y * d->iv[P_STRIDE][0]);
        for (x = v[B_DX]; x < v[B_DX] + v[B_DW] && x < d->iv[P_BUFFER_SIZE][0]; x++) row[x] = (u32)v[B_COLOR];
    }
    return 0;
}
int screen_flush_blits(void *ctx, int flags) { return 0; }

/* ---------------- events ---------------- */
int screen_create_event(void **pe) { *pe = newobj(K_EVT); return 0; }
int screen_destroy_event(void *e) { free(e); return 0; }
int screen_get_event(void *ctx, void *ev, u64 timeout) {
    sobj_t *e = (sobj_t *)ev;
    if (e && wm_next_event((sobj_t *)ctx, e)) return 0;
    touch_poll();
    if (e && touch_next_event(e)) return 0;
    /* No input yet: wait (bounded) and report SCREEN_EVENT_NONE. */
    if (timeout == 0) {} else if (timeout < 20000000ULL) usleep((u32)(timeout / 1000)); else if (!t_active) usleep(20000); else { u32 k; for (k = 0; k < 5; k++) { usleep(4000); if (k < 4) touch_poll(); } }
    if (e && wm_next_event((sobj_t *)ctx, e)) return 0;
    if (e && touch_next_event(e)) return 0;
    if (e) { e->iv[P_TYPE][0] = 0; e->set[P_TYPE] = 1; }
    return 0;
}
int screen_send_event(void *ctx, void *ev, int pid) { return 0; }
int screen_inject_event(void *d, void *ev) { return 0; }
int screen_get_event_property_iv(void *e, u32 pn, s32 *v) { return geti((sobj_t *)e, pn, v); }
int screen_set_event_property_iv(void *e, u32 pn, const s32 *v) { return seti((sobj_t *)e, pn, v); }
int screen_get_event_property_pv(void *e, u32 pn, void **v) { sobj_t *o = (sobj_t *)e; v[0] = (o && pn < NPROP) ? o->pv[pn] : 0; return 0; }
int screen_set_event_property_pv(void *e, u32 pn, void *const *v) { sobj_t *o = (sobj_t *)e; if (o && pn < NPROP) o->pv[pn] = v[0]; return 0; }
int screen_get_event_property_llv(void *e, u32 pn, long long *v) { v[0] = 0; return 0; }
int screen_get_event_property_cv(void *e, u32 pn, s32 len, char *v) { return getcv((sobj_t *)e, pn, len, v); }
int screen_print_packet(int type, void *obj) { return 0; }
