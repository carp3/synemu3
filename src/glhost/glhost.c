/* SPDX-License-Identifier: GPL-2.0-or-later
 *
 * glhost: the host side of the synemu3 GL bridge (protocol: src/shim/gbproto.h).
 *
 * QEMU connects to a Unix stream socket and forwards the guest's batches; each batch is executed here with the
 * host's OpenGL and one reply goes back. Guest processes that use GL (the HMI, the navigation map) each get
 * their own object name tables, their own GL context (macOS: CGL contexts sharing objects with the window's
 * context) and an off-screen surface standing for their Screen window. On every swap the surfaces and the
 * CPU-drawn windows (GB_RASTER) are composed into the display image, which is shown in a window (GLHOST_SHOW)
 * and copied to a shared file for the web UI (GLHOST_FRAME).
 *
 * Environment: GLHOST_SOCK (socket path), GLHOST_CTL (control directory: input.sock, glinput.cmd, gps.json,
 * glshot.req -> glshot.ppm), GLHOST_FRAME, GLHOST_SHOW (1 or 0; default 0, on Linux 1), GLHOST_W / GLHOST_H
 * (window size).
 */
#ifdef __APPLE__
#define GL_SILENCE_DEPRECATION 1
#include <GLUT/glut.h>
#include <OpenGL/gl.h>
#include <OpenGL/glext.h>
#include <OpenGL/OpenGL.h>
#elif defined(_WIN32)
/* Windows: freeglut + GLEW (GL beyond 1.1 is loaded at run time), WGL contexts, TCP instead of unix sockets */
#include <winsock2.h>
#include <ws2tcpip.h>
#include <windows.h>
#include <GL/glew.h>
#include <GL/freeglut.h>
#define poll WSAPoll
#define CLOSESOCK closesocket
#else
#define GL_GLEXT_PROTOTYPES 1
#include <GL/glut.h>
#include <GL/gl.h>
#include <GL/glext.h>
#include <GL/glx.h>                              /* Linux: freeglut on X11, GLX contexts */
#include <X11/extensions/XInput2.h>
#endif
#ifndef CLOSESOCK
#define CLOSESOCK close
#endif
#include <fcntl.h>
#include <math.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#ifndef _WIN32
#include <poll.h>
#include <sys/mman.h>
#include <sys/socket.h>
#include <sys/un.h>
#endif
#include <time.h>
#include <unistd.h>
#include "../shim/gbproto.h"
#include "vdec.h"

typedef uint32_t u32;

static const char *sock_path = "/tmp/glbridge.sock", *ctl_dir = "/tmp";
static int disp_w = 800, disp_h = 480;          /* display size (set by the guest's swaps) */
static int win_w = 800, win_h = 480, window_visible;

static double now(void)
{
    struct timespec ts;
    clock_gettime(CLOCK_MONOTONIC, &ts);
    return ts.tv_sec + ts.tv_nsec * 1e-9;
}

static const char *ctl(const char *name)
{
    static char buf[4][1024];
    static int k;
    k = (k + 1) & 3;
    snprintf(buf[k], sizeof buf[k], "%s/%s", ctl_dir, name);
    return buf[k];
}

static float as_float(u32 v)
{
    union { u32 u; float f; } c;
    c.u = v;
    return c.f;
}

/* ------------------------------------------------------------------------------------------------------------
 * Guest clients
 * ------------------------------------------------------------------------------------------------------------ */
/* A process with several GL windows (GB_WINDOWS): each keeps its own picture. A swap trades the texture just drawn for the
 * window's previous one. Processes with one window do without: they show the texture they draw into. */
typedef struct { u32 id; GLuint tex; int fw, fh, x, y, w, h, z, alpha, opaque, visible; } GlWin;
#define MAX_WINS 12
typedef struct {
    int used, pid, slot;                          /* slot: which of the process's contexts; the objects of all are with 0 */
    int multi; GlWin win[MAX_WINS];
    void *ctx;                                   /* CGLContextObj on macOS */
    GLuint *names[GB_K_COUNT];
    u32 ncap[GB_K_COUNT];
    GLuint array_buf, element_buf, attr_vbo[16], index_vbo;
    GLuint fbo, color, depth;                    /* window surface */
    int fw, fh;
    int shown, visible, x, y, w, h, z, alpha, opaque;
    int logged;
    u32 one;                                     /* the only window's id, before there are several */
} Client;

#define MAX_CLIENTS 48
static Client clients[MAX_CLIENTS], *cl = &clients[0];   /* clients[0]: batches without GB_CLIENT */
static int need_present;

#ifdef __APPLE__
static CGLContextObj main_ctx, active_ctx;
static void make_current(CGLContextObj c)
{
    if (!c) c = main_ctx;
    if (c && c != active_ctx) {
        glFlush();
        CGLSetCurrentContext(c);
        active_ctx = c;
    }
}
#elif defined(_WIN32)
static HGLRC main_ctx, active_ctx;
static HDC main_dc;
static void make_current(HGLRC c)
{
    if (!c) c = main_ctx;
    if (c && c != active_ctx) {
        glFlush();
        wglMakeCurrent(main_dc, c);
        active_ctx = c;
    }
}
#else
static GLXContext main_ctx, active_ctx;
static Display *main_dpy;
static GLXDrawable main_draw;
static void make_current(GLXContext c)
{
    if (!c) c = main_ctx;
    if (c && c != active_ctx) {
        glFlush();
        glXMakeCurrent(main_dpy, main_draw, c);
        active_ctx = c;
    }
}
/* a context with the window's framebuffer configuration, sharing objects with it */
static GLXContext new_shared_context(void)
{
    int id = 0, n = 0, attrs[] = { GLX_FBCONFIG_ID, 0, None };
    GLXFBConfig *cf;
    GLXContext c = NULL;
    if (glXQueryContext(main_dpy, main_ctx, GLX_FBCONFIG_ID, &id) != Success) return NULL;
    attrs[1] = id;
    cf = glXChooseFBConfig(main_dpy, DefaultScreen(main_dpy), attrs, &n);
    if (cf && n > 0) c = glXCreateNewContext(main_dpy, cf[0], GLX_RGBA_TYPE, main_ctx, True);
    if (cf) XFree(cf);
    return c;
}
#endif

static void surface_size(Client *c, int w, int h)
{
    if (c->fbo && c->fw == w && c->fh == h) return;
    if (!c->fbo) {
        glGenFramebuffersEXT(1, &c->fbo);
        glGenTextures(1, &c->color);
        glGenRenderbuffersEXT(1, &c->depth);
    }
    c->fw = w; c->fh = h;
    glBindTexture(GL_TEXTURE_2D, c->color);
    glTexImage2D(GL_TEXTURE_2D, 0, GL_RGBA8, w, h, 0, GL_RGBA, GL_UNSIGNED_BYTE, NULL);
    glTexParameteri(GL_TEXTURE_2D, GL_TEXTURE_MIN_FILTER, GL_LINEAR);
    glTexParameteri(GL_TEXTURE_2D, GL_TEXTURE_MAG_FILTER, GL_LINEAR);
    glTexParameteri(GL_TEXTURE_2D, GL_TEXTURE_WRAP_S, GL_CLAMP_TO_EDGE);
    glTexParameteri(GL_TEXTURE_2D, GL_TEXTURE_WRAP_T, GL_CLAMP_TO_EDGE);
    glBindRenderbufferEXT(GL_RENDERBUFFER_EXT, c->depth);
    glRenderbufferStorageEXT(GL_RENDERBUFFER_EXT, GL_DEPTH24_STENCIL8_EXT, w, h);
    glBindFramebufferEXT(GL_FRAMEBUFFER_EXT, c->fbo);
    glFramebufferTexture2DEXT(GL_FRAMEBUFFER_EXT, GL_COLOR_ATTACHMENT0_EXT, GL_TEXTURE_2D, c->color, 0);
    glFramebufferRenderbufferEXT(GL_FRAMEBUFFER_EXT, GL_DEPTH_ATTACHMENT_EXT, GL_RENDERBUFFER_EXT, c->depth);
    glFramebufferRenderbufferEXT(GL_FRAMEBUFFER_EXT, GL_STENCIL_ATTACHMENT_EXT, GL_RENDERBUFFER_EXT, c->depth);
    glViewport(0, 0, w, h);
    glClearColor(0, 0, 0, 1);
    glClear(GL_COLOR_BUFFER_BIT | GL_DEPTH_BUFFER_BIT | GL_STENCIL_BUFFER_BIT);
    fprintf(stderr, "[glhost] pid %d: surface %dx%d\n", c->pid, w, h);
}

/* the texture the client draws into: a new one, or a window's old one, of the size of the frame buffer. The client's own
 * bindings stay as they are: it does not know about this. */
static void draw_into(Client *c, GLuint tex, int fw, int fh)
{
    GLint fb = 0, t = 0;
    glGetIntegerv(GL_FRAMEBUFFER_BINDING_EXT, &fb); glGetIntegerv(GL_TEXTURE_BINDING_2D, &t);
    if (!tex) glGenTextures(1, &tex);
    glBindTexture(GL_TEXTURE_2D, tex);
    if (fw != c->fw || fh != c->fh) {
        GLint pbo = 0;
        glGetIntegerv(GL_PIXEL_UNPACK_BUFFER_BINDING, &pbo); glBindBuffer(GL_PIXEL_UNPACK_BUFFER, 0);
        glTexImage2D(GL_TEXTURE_2D, 0, GL_RGBA8, c->fw, c->fh, 0, GL_RGBA, GL_UNSIGNED_BYTE, NULL);
        glBindBuffer(GL_PIXEL_UNPACK_BUFFER, pbo);
        glTexParameteri(GL_TEXTURE_2D, GL_TEXTURE_MIN_FILTER, GL_LINEAR);
        glTexParameteri(GL_TEXTURE_2D, GL_TEXTURE_MAG_FILTER, GL_LINEAR);
        glTexParameteri(GL_TEXTURE_2D, GL_TEXTURE_WRAP_S, GL_CLAMP_TO_EDGE);
        glTexParameteri(GL_TEXTURE_2D, GL_TEXTURE_WRAP_T, GL_CLAMP_TO_EDGE);
    }
    c->color = tex;
    glBindFramebufferEXT(GL_FRAMEBUFFER_EXT, c->fbo);
    glFramebufferTexture2DEXT(GL_FRAMEBUFFER_EXT, GL_COLOR_ATTACHMENT0_EXT, GL_TEXTURE_2D, tex, 0);
    glBindTexture(GL_TEXTURE_2D, t); glBindFramebufferEXT(GL_FRAMEBUFFER_EXT, fb);
}
static GlWin *find_win(Client *c, u32 id, int make)
{
    int i;
    for (i = 0; i < MAX_WINS; i++) if (c->win[i].id == id && id) return &c->win[i];
    if (make) for (i = 0; i < MAX_WINS; i++) if (!c->win[i].id) { GLuint t = c->win[i].tex; int fw = c->win[i].fw, fh = c->win[i].fh;
        memset(&c->win[i], 0, sizeof c->win[i]); c->win[i].tex = t; c->win[i].fw = fw; c->win[i].fh = fh; c->win[i].id = id; return &c->win[i]; }
    return NULL;
}
/* the window's new picture is what the client has just drawn */
static void take_picture(Client *c, GlWin *w)
{
    GLuint old = w->tex; int fw = w->fw, fh = w->fh;
    w->tex = c->color; w->fw = c->fw; w->fh = c->fh;
    draw_into(c, old, old ? fw : 0, old ? fh : 0);
}

/* make the client's GL context current (created on first use) */
static void enter_client(void)
{
#ifdef __APPLE__
    if (cl != &clients[0] && !cl->ctx && main_ctx) {
        CGLContextObj c = NULL;
        GLint zero = 0;
        if (CGLCreateContext(CGLGetPixelFormat(main_ctx), main_ctx, &c) != kCGLNoError || !c) {
            fprintf(stderr, "[glhost] pid %d: no own GL context, sharing the main one\n", cl->pid);
            cl->ctx = main_ctx;
        } else {
            cl->ctx = c;
            CGLSetParameter(c, kCGLCPSwapInterval, &zero);
        }
        make_current(cl->ctx);
        surface_size(cl, disp_w, disp_h);
        return;
    }
    make_current(cl->ctx);
#elif defined(_WIN32)
    if (cl != &clients[0] && !cl->ctx && main_ctx) {
        HGLRC c = wglCreateContext(main_dc);
        if (!c || !wglShareLists(main_ctx, c)) {
            fprintf(stderr, "[glhost] pid %d: no own GL context, sharing the main one\n", cl->pid);
            if (c) wglDeleteContext(c);
            cl->ctx = main_ctx;
        } else {
            cl->ctx = c;
        }
        make_current(cl->ctx);
        surface_size(cl, disp_w, disp_h);
        return;
    }
    make_current(cl->ctx);
#else
    if (cl != &clients[0] && !cl->ctx && main_ctx) {
        GLXContext c = new_shared_context();
        if (!c) {
            fprintf(stderr, "[glhost] pid %d: no own GL context, sharing the main one\n", cl->pid);
            cl->ctx = main_ctx;
        } else {
            cl->ctx = c;
        }
        make_current(cl->ctx);
        surface_size(cl, disp_w, disp_h);
        return;
    }
    make_current(cl->ctx);
#endif
    if (!cl->fbo) surface_size(cl, disp_w, disp_h);
}

static void enter_main(void)
{
    make_current(main_ctx);
}

/* the process has ended: free what it had, and take its window off the display */
static void free_client(Client *c, const char *why)
{
    int k, shown = c->shown && c->visible;
    u32 i;
    fprintf(stderr, "[glhost] GL process %d %s\n", c->pid, why);
    if (c->ctx || c->ncap[GB_K_TEXTURE] || c->ncap[GB_K_BUFFER] || c->ncap[GB_K_PROGRAM]) {
        make_current(c->ctx);
        for (k = 0; k < GB_K_COUNT; k++)
            for (i = 1; i < c->ncap[k]; i++) {
                GLuint h = c->names[k][i];
                if (!h) continue;
                switch (k) {
                case GB_K_TEXTURE: glDeleteTextures(1, &h); break;
                case GB_K_BUFFER: glDeleteBuffers(1, &h); break;
                case GB_K_FRAMEBUFFER: glDeleteFramebuffersEXT(1, &h); break;
                case GB_K_RENDERBUFFER: glDeleteRenderbuffersEXT(1, &h); break;
                case GB_K_PROGRAM: if (glIsShader(h)) glDeleteShader(h); else glDeleteProgram(h); break;
                }
            }
        for (i = 0; i < 16; i++) if (c->attr_vbo[i]) glDeleteBuffers(1, &c->attr_vbo[i]);
        if (c->index_vbo) glDeleteBuffers(1, &c->index_vbo);
        for (i = 0; i < MAX_WINS; i++) if (c->win[i].tex) { if (c->win[i].id && c->win[i].visible) shown = 1; glDeleteTextures(1, &c->win[i].tex); }
        if (c->fbo) {
            glBindFramebufferEXT(GL_FRAMEBUFFER_EXT, 0);
            glDeleteFramebuffersEXT(1, &c->fbo);
            glDeleteTextures(1, &c->color);
            glDeleteRenderbuffersEXT(1, &c->depth);
        }
        make_current(main_ctx);
        if (c->ctx && c->ctx != main_ctx) {
#ifdef __APPLE__
            CGLDestroyContext(c->ctx);
#elif defined(_WIN32)
            wglDeleteContext(c->ctx);
#else
            glXDestroyContext(main_dpy, c->ctx);
#endif
        }
    }
    for (k = 0; k < GB_K_COUNT; k++) free(c->names[k]);
    memset(c, 0, sizeof *c);
    if (cl == c) cl = &clients[0];
    if (shown) need_present = 1;
}
static void raster_gone(int pid);
static void client_gone(int pid, int slot)
{
    int i;
    if (slot > 0) {
        for (i = 1; i < MAX_CLIENTS; i++)
            if (clients[i].used && clients[i].pid == pid && clients[i].slot == slot && &clients[i] != cl) free_client(&clients[i], "has closed a context");
        return;
    }
    raster_gone(pid);
    for (i = 1; i < MAX_CLIENTS; i++) if (clients[i].used && clients[i].pid == pid && clients[i].slot && &clients[i] != cl) free_client(&clients[i], "has ended (context)");
    for (i = 1; i < MAX_CLIENTS; i++) if (clients[i].used && clients[i].pid == pid && &clients[i] != cl) free_client(&clients[i], "has ended");
}

static void select_client(int pid, int slot)
{
    int i, free_slot = -1;
    for (i = 1; i < MAX_CLIENTS; i++) {
        if (clients[i].used && clients[i].pid == pid && clients[i].slot == slot) { cl = &clients[i]; return; }
        if (free_slot < 0 && !clients[i].used) free_slot = i;
    }
    if (free_slot < 0) {
        fprintf(stderr, "[glhost] too many GL processes (pid %d)\n", pid);
        cl = &clients[0];
        return;
    }
    cl = &clients[free_slot];
    memset(cl, 0, sizeof *cl);
    cl->used = 1; cl->pid = pid; cl->slot = slot; cl->visible = 1; cl->alpha = 255;
    fprintf(stderr, slot ? "[glhost] GL process %d: another context, %d\n" : "[glhost] new GL process %d\n", pid, slot);
}
/* who has the names: textures, buffers, programs and renderbuffers belong to all contexts of a process, framebuffers to one */
static Client *owner(int kind)
{
    Client *me = cl, *r;
    if (!cl->slot || kind == GB_K_FRAMEBUFFER) return cl;
    select_client(me->pid, 0); r = cl; cl = me;
    return r;
}

/* guest name -> host name */
static void name_set(int kind, u32 guest, GLuint host)
{
    u32 cap; Client *cl;
    if (kind < 0 || kind >= GB_K_COUNT || guest >= (1u << 22)) return;
    cl = owner(kind); cap = cl->ncap[kind];
    if (guest >= cap) {
        u32 n = cap ? cap : 1024;
        while (n <= guest) n *= 2;
        cl->names[kind] = realloc(cl->names[kind], n * sizeof(GLuint));
        memset(cl->names[kind] + cap, 0, (n - cap) * sizeof(GLuint));
        cl->ncap[kind] = n;
    }
    cl->names[kind][guest] = host;
}
static GLuint name_get(int kind, u32 guest)
{
    Client *o;
    if (kind == GB_K_FRAMEBUFFER && guest == 0) return cl->fbo;    /* the default framebuffer = window surface */
    if (!guest || kind < 0 || kind >= GB_K_COUNT) return 0;
    o = owner(kind);
    return guest < o->ncap[kind] ? o->names[kind][guest] : 0;
}
#define TEX(g) name_get(GB_K_TEXTURE, g)
#define BUF(g) name_get(GB_K_BUFFER, g)
#define FBO(g) name_get(GB_K_FRAMEBUFFER, g)
#define RBO(g) name_get(GB_K_RENDERBUFFER, g)
#define OBJ(g) name_get(GB_K_PROGRAM, g)

/* ------------------------------------------------------------------------------------------------------------
 * Reply buffer
 * ------------------------------------------------------------------------------------------------------------ */
static u32 reply[(GB_HALF) / 4];
static u32 reply_len;
static void reply_word(u32 v) { reply[0] = v; reply_len = 4; }
static void reply_data(const void *d, u32 n)
{
    if (n > sizeof reply) n = sizeof reply;
    memmove(reply, d, n);
    reply_len = n;
}

/* ------------------------------------------------------------------------------------------------------------
 * GLSL ES 1.00 -> desktop GLSL 1.20 (macOS legacy contexts)
 * ------------------------------------------------------------------------------------------------------------ */
static int starts(const char *line, const char *end, const char *word)
{
    size_t n = strlen(word);
    return (size_t)(end - line) >= n && !memcmp(line, word, n);
}
static const char *skip_blank(const char *p, const char *end)
{
    while (p < end && (*p == ' ' || *p == '\t' || *p == '\r')) p++;
    return p;
}
static char *translate_shader(const char *src, u32 n, GLint *out_len)
{
    static const char prologue[] = "#version 120\n#define highp\n#define mediump\n#define lowp\n"
                                   "#define samplerExternalOES sampler2D\n";
    char *out = malloc(n + sizeof prologue + 64), *o = out;
    const char *p = src, *end = src + n;
    memcpy(o, prologue, sizeof prologue - 1);
    o += sizeof prologue - 1;
    while (p < end) {
        const char *eol = memchr(p, '\n', end - p), *s;
        if (!eol) eol = end;
        s = skip_blank(p, eol);
        if (starts(s, eol, "#version") || starts(s, eol, "#extension")) {
            /* dropped: the prologue sets the version; ES extensions do not exist here */
        } else if (starts(s, eol, "precision") && (s + 9 < eol) && (s[9] == ' ' || s[9] == '\t')) {
            /* precision statements are ES only */
        } else if (starts(s, eol, "#ifdef GL_FRAGMENT_PRECISION_HIGH")) {
            o += sprintf(o, "#if 1");               /* highp exists in every stage here */
        } else if (starts(s, eol, "#ifndef GL_FRAGMENT_PRECISION_HIGH")) {
            o += sprintf(o, "#if 0");
        } else {
            int drop = 0;
            if (starts(s, eol, "#define")) {         /* "#define highp" etc. would clash with the prologue */
                const char *q = skip_blank(s + 7, eol), *r = q;
                while (r < eol && *r != ' ' && *r != '\t' && *r != '\r') r++;
                if ((starts(q, r, "highp") && r - q == 5) || (starts(q, r, "mediump") && r - q == 7) ||
                    (starts(q, r, "lowp") && r - q == 4))
                    drop = skip_blank(r, eol) == eol;
            }
            if (!drop) { memcpy(o, p, eol - p); o += eol - p; }
        }
        *o++ = '\n';
        p = eol + 1;
    }
    *o = 0;
    *out_len = (GLint)(o - out);
    return out;
}

/* ------------------------------------------------------------------------------------------------------------
 * CPU-drawn windows (GB_RASTER)
 * ------------------------------------------------------------------------------------------------------------ */
typedef struct { u32 id; GLuint tex; int x, y, w, h, z, visible, alpha, opaque, ready, pid; } Raster;
static Raster rasters[16];

/* the process has ended: its CPU-drawn windows go too, as on the real Screen */
static void raster_gone(int pid)
{
    int i;
    for (i = 0; i < 16; i++) if (rasters[i].id && rasters[i].pid == pid) {
        if (rasters[i].tex) { make_current(main_ctx); glDeleteTextures(1, &rasters[i].tex); }
        memset(&rasters[i], 0, sizeof(Raster)); need_present = 1;
    }
}
static Raster *raster_slot(u32 id)
{
    int i, free_slot = -1;
    for (i = 0; i < 16; i++) {
        if (rasters[i].id == id && rasters[i].pid == cl->pid) return &rasters[i];      /* the id is an address in that process */
        if (free_slot < 0 && !rasters[i].id) free_slot = i;
    }
    if (free_slot < 0) return NULL;
    memset(&rasters[free_slot], 0, sizeof(Raster));
    rasters[free_slot].id = id; rasters[free_slot].pid = cl->pid;
    return &rasters[free_slot];
}
static unsigned char clamp255(int v) { return v < 0 ? 0 : v > 255 ? 255 : (unsigned char)v; }
static void yuv_to_rgba(unsigned char *o, int y, int u, int v)     /* BT.601, limited range */
{
    int c = 298 * (y - 16), d = u - 128, e = v - 128;
    o[0] = clamp255((c + 409 * e + 128) >> 8);
    o[1] = clamp255((c - 100 * d - 208 * e + 128) >> 8);
    o[2] = clamp255((c + 516 * d + 128) >> 8);
    o[3] = 255;
}
/* args: id x y dw dh w h stride format z visible alpha nbytes, pixels (Screen formats) */
static void raster(const u32 *a, u32 n)
{
    Raster *r = raster_slot(a[0]);
    u32 w = a[5], h = a[6], stride = a[7], fmt = a[8], bytes = a[12];
    const unsigned char *px = (const unsigned char *)(a + 13);
    unsigned char *rgba = NULL;
    GLenum ifmt = GL_RGBA8, efmt = GL_RGBA, etype = GL_UNSIGNED_BYTE;
    const void *data = px;
    int row_len = 0, opaque = 1;
    if (!r) return;
    r->x = a[1]; r->y = a[2]; r->w = a[3]; r->h = a[4]; r->z = (int)a[9]; r->visible = a[10]; r->alpha = a[11];
    need_present = 1;
    if (!bytes || !w || !h || bytes > (n - 13) * 4) return;
    switch (fmt) {
    case 8: case 9:                              /* RGBA8888 / RGBX8888: stored B,G,R,A */
        efmt = GL_BGRA; row_len = stride / 4; opaque = fmt == 9; break;
    case 6:                                      /* RGB565 */
        ifmt = GL_RGB8; efmt = GL_RGB; etype = GL_UNSIGNED_SHORT_5_6_5; row_len = stride / 2; break;
    case 7: {                                    /* RGB888: B,G,R */
        u32 x, y;
        rgba = malloc((size_t)w * h * 4);
        for (y = 0; y < h; y++)
            for (x = 0; x < w; x++) {
                const unsigned char *s = px + y * stride + x * 3;
                unsigned char *o = rgba + ((size_t)y * w + x) * 4;
                o[0] = s[2]; o[1] = s[1]; o[2] = s[0]; o[3] = 255;
            }
        break; }
    case 14: case 15: {                          /* UYVY / YUY2 (4:2:2) */
        u32 x, y;
        rgba = malloc((size_t)w * h * 4);
        for (y = 0; y < h; y++)
            for (x = 0; x + 1 < w; x += 2) {
                const unsigned char *s = px + y * stride + x * 2;
                unsigned char *o = rgba + ((size_t)y * w + x) * 4;
                if (fmt == 14) { yuv_to_rgba(o, s[1], s[0], s[2]); yuv_to_rgba(o + 4, s[3], s[0], s[2]); }
                else { yuv_to_rgba(o, s[0], s[1], s[3]); yuv_to_rgba(o + 4, s[2], s[1], s[3]); }
            }
        break; }
    case 12: {                                   /* NV12: h luma rows, then (h+1)/2 rows of interleaved Cb,Cr */
        u32 x, y;
        if (bytes < stride * h + stride * ((h + 1) / 2)) return;
        rgba = malloc((size_t)w * h * 4);
        for (y = 0; y < h; y++) {
            const unsigned char *Y = px + (size_t)y * stride, *C = px + (size_t)stride * h + (size_t)(y / 2) * stride;
            for (x = 0; x < w; x++) yuv_to_rgba(rgba + ((size_t)y * w + x) * 4, Y[x], C[x & ~1u], C[x | 1u]);
        }
        break; }
    default: {
        static int warned;
        if (warned++ < 4) fprintf(stderr, "[glhost] window pixel format %u not supported\n", fmt);
        return; }
    }
    if (fmt == 7 || fmt == 12 || fmt == 14 || fmt == 15) data = rgba;
    if (!r->tex) glGenTextures(1, &r->tex);
    glBindTexture(GL_TEXTURE_2D, r->tex);
    glTexParameteri(GL_TEXTURE_2D, GL_TEXTURE_MIN_FILTER, GL_LINEAR);
    glTexParameteri(GL_TEXTURE_2D, GL_TEXTURE_MAG_FILTER, GL_LINEAR);
    glTexParameteri(GL_TEXTURE_2D, GL_TEXTURE_WRAP_S, GL_CLAMP_TO_EDGE);
    glTexParameteri(GL_TEXTURE_2D, GL_TEXTURE_WRAP_T, GL_CLAMP_TO_EDGE);
    glPixelStorei(GL_UNPACK_ALIGNMENT, rgba ? 4 : 2);
    glPixelStorei(GL_UNPACK_ROW_LENGTH, rgba ? 0 : row_len);
    glTexImage2D(GL_TEXTURE_2D, 0, ifmt, w, h, 0, efmt, etype, data);
    glPixelStorei(GL_UNPACK_ROW_LENGTH, 0);
    free(rgba);
    r->opaque = opaque || fmt != 8;
    r->ready = 1;
}

/* ------------------------------------------------------------------------------------------------------------
 * Composition, window, web frame
 * ------------------------------------------------------------------------------------------------------------ */
static GLuint comp_fbo, comp_tex;
static int comp_w, comp_h;
static unsigned char *frame_map;
static size_t frame_len;
static double frame_time;
static int frame_pending;

static void quad(float x0, float y0, float x1, float y1, float u0, float v0, float u1, float v1)
{
    glBegin(GL_QUADS);
    glTexCoord2f(u0, v0); glVertex2f(x0, y0);
    glTexCoord2f(u1, v0); glVertex2f(x1, y0);
    glTexCoord2f(u1, v1); glVertex2f(x1, y1);
    glTexCoord2f(u0, v1); glVertex2f(x0, y1);
    glEnd();
}
static float nx(int x) { return x * 2.0f / disp_w - 1; }
static float ny(int y) { return 1 - y * 2.0f / disp_h; }

static void compose(void)
{
    /* what is shown: the window of client i (i < MAX_CLIENTS), then raster windows, then windows of clients that have several */
    enum { FIRST_WIN = MAX_CLIENTS + 16 };
    int order[FIRST_WIN + MAX_CLIENTS * MAX_WINS], n = 0, i, j;
    enter_main();
    if (!comp_fbo || comp_w != disp_w || comp_h != disp_h) {
        if (!comp_fbo) { glGenFramebuffersEXT(1, &comp_fbo); glGenTextures(1, &comp_tex); }
        glBindTexture(GL_TEXTURE_2D, comp_tex);
        glTexImage2D(GL_TEXTURE_2D, 0, GL_RGBA8, disp_w, disp_h, 0, GL_RGBA, GL_UNSIGNED_BYTE, NULL);
        glTexParameteri(GL_TEXTURE_2D, GL_TEXTURE_MIN_FILTER, GL_LINEAR);
        glTexParameteri(GL_TEXTURE_2D, GL_TEXTURE_MAG_FILTER, GL_LINEAR);
        glBindFramebufferEXT(GL_FRAMEBUFFER_EXT, comp_fbo);
        glFramebufferTexture2DEXT(GL_FRAMEBUFFER_EXT, GL_COLOR_ATTACHMENT0_EXT, GL_TEXTURE_2D, comp_tex, 0);
        comp_w = disp_w; comp_h = disp_h;
    }
    glBindFramebufferEXT(GL_FRAMEBUFFER_EXT, comp_fbo);
    glViewport(0, 0, disp_w, disp_h);
    glUseProgram(0);
    glDisable(GL_SCISSOR_TEST); glDisable(GL_DEPTH_TEST); glDisable(GL_STENCIL_TEST); glDisable(GL_CULL_FACE);
    glColorMask(1, 1, 1, 1);
    glClearColor(0, 0, 0, 1);
    glClear(GL_COLOR_BUFFER_BIT);
    glMatrixMode(GL_PROJECTION); glLoadIdentity();
    glMatrixMode(GL_MODELVIEW); glLoadIdentity();
    glActiveTexture(GL_TEXTURE0);
    glEnable(GL_TEXTURE_2D);
    glEnable(GL_BLEND);

    /* All windows by z order, GL and CPU-drawn (raster) alike, as Screen stacks them: the camera window (SS_RVC,
     * raster) lies under the HMI, whose camera screen is transparent where the picture shows. The lowest window is
     * drawn opaque, the GL windows above it blended (premultiplied alpha, like Screen). order[] holds client
     * indexes, and raster indexes + MAX_CLIENTS. */
    for (i = 0; i < MAX_CLIENTS; i++)
        if (!clients[i].multi && clients[i].shown && clients[i].visible && clients[i].color) order[n++] = i;
    for (i = 0; i < MAX_CLIENTS * MAX_WINS; i++) {
        Client *c = &clients[i / MAX_WINS]; GlWin *w = &c->win[i % MAX_WINS];
        if (c->used && c->multi && w->id && w->visible && w->tex && w->w) order[n++] = FIRST_WIN + i;
    }
    for (i = 0; i < 16; i++)
        if (rasters[i].id && rasters[i].ready && rasters[i].visible) order[n++] = MAX_CLIENTS + i;
#define GW(k) (&clients[((k) - FIRST_WIN) / MAX_WINS].win[((k) - FIRST_WIN) % MAX_WINS])
#define WZ(k) ((k) < MAX_CLIENTS ? clients[k].z : (k) < FIRST_WIN ? rasters[(k) - MAX_CLIENTS].z : GW(k)->z)
    for (i = 1; i < n; i++)
        for (j = i; j > 0 && WZ(order[j]) < WZ(order[j - 1]); j--) {
            int t = order[j]; order[j] = order[j - 1]; order[j - 1] = t;
        }
    {   /* log the stacking when it changes: pid (GL) or R<id> (raster), z, bottom first */
        static char last[512]; char cur[512]; int l = 0;
        for (i = 0; i < n && l < 480; i++)
            if (order[i] >= FIRST_WIN) l += snprintf(cur + l, sizeof cur - l, " %d/%x:%d", clients[(order[i] - FIRST_WIN) / MAX_WINS].pid, GW(order[i])->id, WZ(order[i])); else
            l += order[i] < MAX_CLIENTS ? snprintf(cur + l, sizeof cur - l, " %d:%d", clients[order[i]].pid, WZ(order[i]))
                                        : snprintf(cur + l, sizeof cur - l, " R%x:%d", rasters[order[i] - MAX_CLIENTS].id, WZ(order[i]));
        cur[l] = 0;
        if (strcmp(cur, last)) { memcpy(last, cur, l + 1); fprintf(stderr, "[glhost] stack%s\n", cur); }
    }
#undef WZ
    for (i = 0; i < n; i++) {
        if (order[i] < MAX_CLIENTS || order[i] >= FIRST_WIN) {
            GlWin one, *c = order[i] >= FIRST_WIN ? GW(order[i]) : &one;
            if (c == &one) { Client *k = &clients[order[i]]; one = (GlWin){0, k->color, k->fw, k->fh, k->x, k->y, k->w, k->h, k->z, k->alpha, k->opaque, 1}; }
            float a = (c->alpha < 0 ? 0 : c->alpha > 255 ? 255 : c->alpha) / 255.0f;
            glBindTexture(GL_TEXTURE_2D, c->tex);
            if (i == 0) glBlendFunc(GL_ONE, GL_ZERO);
            else if (c->opaque) {                    /* its pixels' alpha means nothing: only the window's own alpha */
                glBlendColor(0, 0, 0, a);
                glBlendFunc(GL_CONSTANT_ALPHA, GL_ONE_MINUS_CONSTANT_ALPHA);
            } else glBlendFunc(GL_ONE, GL_ONE_MINUS_SRC_ALPHA);
            glTexEnvi(GL_TEXTURE_ENV, GL_TEXTURE_ENV_MODE, GL_MODULATE);
            if (c->opaque) glColor4f(1, 1, 1, 1); else glColor4f(i ? a : 1, i ? a : 1, i ? a : 1, i ? a : 1);
            quad(nx(c->x), ny(c->y + c->h), nx(c->x + c->w), ny(c->y),
                 0, 0, c->fw ? (float)c->w / c->fw : 1, c->fh ? (float)c->h / c->fh : 1);
    } else {
            Raster *r = &rasters[order[i] - MAX_CLIENTS];
            float a = r->alpha / 255.0f;
            glBindTexture(GL_TEXTURE_2D, r->tex);
            glBlendFunc(GL_SRC_ALPHA, GL_ONE_MINUS_SRC_ALPHA);
            glTexEnvi(GL_TEXTURE_ENV, GL_TEXTURE_ENV_MODE, r->opaque && a >= 1 ? GL_REPLACE : GL_MODULATE);
            if (r->opaque) glColor4f(1, 1, 1, a);
            else glColor4f(1, 1, 1, a);
            quad(nx(r->x), ny(r->y), nx(r->x + r->w), ny(r->y + r->h), 0, 0, 1, 1);
    }
    }
    glDisable(GL_BLEND);
    glTexEnvi(GL_TEXTURE_ENV, GL_TEXTURE_ENV_MODE, GL_MODULATE);
    glColor4f(1, 1, 1, 1);
    glDisable(GL_TEXTURE_2D);
}

static void read_display(unsigned char *rgb)
{
    GLint pbo = 0;
    glBindFramebufferEXT(GL_FRAMEBUFFER_EXT, comp_fbo);
    glGetIntegerv(GL_PIXEL_PACK_BUFFER_BINDING, &pbo);
    glBindBuffer(GL_PIXEL_PACK_BUFFER, 0);
    glPixelStorei(GL_PACK_ROW_LENGTH, 0); glPixelStorei(GL_PACK_SKIP_ROWS, 0); glPixelStorei(GL_PACK_SKIP_PIXELS, 0);
    glPixelStorei(GL_PACK_ALIGNMENT, 1);
    glReadPixels(0, 0, disp_w, disp_h, GL_RGB, GL_UNSIGNED_BYTE, rgb);
    glPixelStorei(GL_PACK_ALIGNMENT, 4);
    glBindBuffer(GL_PIXEL_PACK_BUFFER, pbo);
}

/* Web frame file: u32 header[8] = {'IDFR' magic, sequence (complete), width, height, sequence being written},
 * then RGB rows top-down. The reader drops copies whose two sequence numbers differ. */
static void export_frame(void)
{
    static unsigned char *rgb;
    static size_t cap;
    size_t row = (size_t)disp_w * 3, need = row * disp_h;
    u32 *h = (u32 *)frame_map;
    double t = now();
    int y;
    if (!frame_map || !comp_fbo) return;
    frame_pending = 1;
    if (t - frame_time < 0.015) return;          /* merges swaps of several processes; 33 ms would halve 30 fps */
    if (32 + need > frame_len) return;
    frame_time = t; frame_pending = 0;
    if (cap < need) { cap = need; rgb = realloc(rgb, cap); }
    enter_main();
    read_display(rgb);
    h[4] = h[1] + 1;
    __sync_synchronize();
    for (y = 0; y < disp_h; y++) memcpy(frame_map + 32 + y * row, rgb + (size_t)(disp_h - 1 - y) * row, row);
    h[0] = 0x52464449; h[2] = disp_w; h[3] = disp_h;
    __sync_synchronize();
    h[1]++;
}

static void screenshot(void)
{
    unsigned char *rgb;
    FILE *f;
    int y;
    if (access(ctl("glshot.req"), F_OK) || !comp_fbo) return;
    unlink(ctl("glshot.req"));
    rgb = malloc((size_t)disp_w * disp_h * 3);
    enter_main();
    read_display(rgb);
    f = fopen(ctl("glshot.ppm"), "wb");
    if (f) {
        fprintf(f, "P6\n%d %d\n255\n", disp_w, disp_h);
        for (y = disp_h - 1; y >= 0; y--) fwrite(rgb + (size_t)y * disp_w * 3, 1, (size_t)disp_w * 3, f);
        fclose(f);
    }
    free(rgb);
}

static void present(void)
{
    int shown_h;
    need_present = 0;
    compose();
    screenshot();
    export_frame();
    if (!window_visible) return;
    win_w = glutGet(GLUT_WINDOW_WIDTH); win_h = glutGet(GLUT_WINDOW_HEIGHT);
    glBindFramebufferEXT(GL_FRAMEBUFFER_EXT, 0);
    glViewport(0, 0, win_w, win_h);
    glClearColor(0, 0, 0, 1);
    glClear(GL_COLOR_BUFFER_BIT);
    shown_h = (int)((float)win_w * disp_h / disp_w);
    glViewport(0, win_h - shown_h, win_w, shown_h);
    glEnable(GL_TEXTURE_2D);
    glBindTexture(GL_TEXTURE_2D, comp_tex);
    glTexEnvi(GL_TEXTURE_ENV, GL_TEXTURE_ENV_MODE, GL_REPLACE);
    quad(-1, -1, 1, 1, 0, 0, 1, 1);
    glTexEnvi(GL_TEXTURE_ENV, GL_TEXTURE_ENV_MODE, GL_MODULATE);
    glDisable(GL_TEXTURE_2D);
    glutSwapBuffers();
}

/* ------------------------------------------------------------------------------------------------------------
 * Input (touch from the web UI or the window) and GPS
 * ------------------------------------------------------------------------------------------------------------ */
static u32 events[1024 * 4], nevents;
#ifndef _WIN32
static int input_fd = -1;
#endif

static void push_event(u32 type, u32 code, u32 value, u32 unit)
{
    u32 *e;
    if (nevents >= 1024) return;
    e = events + nevents * 4;
    e[0] = type; e[1] = code; e[2] = value; e[3] = unit;
    nevents++;
}
/* "TYPE A B [UNIT]": 110/111/112 = touch down/move/up at display pixel A,B; other types are passed through */
static void input_line(const char *line)
{
    u32 type, a, b, unit = 0xffff;
    if (sscanf(line, "%u %u %u %u", &type, &a, &b, &unit) < 3) return;
    if (type >= 110 && type <= 112) {
        static const u32 map[] = {GB_EV_TOUCH_DOWN, GB_EV_TOUCH_MOVE, GB_EV_TOUCH_UP};
        push_event(map[type - 110], a, b, unit < 10 ? unit : 0);      /* UNIT: which finger */
    } else {
        push_event(type, a, b, unit);
    }
}
static void poll_input(void)
{
    char line[256];
    FILE *f;
#ifndef _WIN32
    ssize_t n;
    if (input_fd >= 0)
        while ((n = recv(input_fd, line, sizeof line - 1, MSG_DONTWAIT)) > 0) { line[n] = 0; input_line(line); }
#endif
    if (access(ctl("glinput.cmd"), F_OK)) return;
    /* Take the file away before reading it: a line added between the last read and the delete was lost, and on Windows,
       where a file the web server has open cannot be deleted, the lines were read twice. There the rename fails too,
       and the file waits for the next poll. */
    unlink(ctl("glinput.rd"));
    if (rename(ctl("glinput.cmd"), ctl("glinput.rd"))) return;
    f = fopen(ctl("glinput.rd"), "r");
    if (!f) return;
    while (fgets(line, sizeof line, f)) input_line(line);
    fclose(f);
    unlink(ctl("glinput.rd"));
}
static int window_to_display(int x, int y, u32 *dx, u32 *dy)
{
    int shown_h = (int)((float)win_w * disp_h / disp_w);
    if (x < 0 || y < 0 || x >= win_w || y >= shown_h) return 0;
    *dx = (u32)(x * disp_w / win_w);
    *dy = (u32)(y * disp_h / shown_h);
    return 1;
}
#ifdef __linux__
/* A finger on a touch screen. Under Xwayland (seen with GNOME 50) the window gets neither a click nor a touch event for
   it, only the raw events on the root window arrive, with positions from 0 to 65535 across the screen. */
static Display *touch_dpy;
static int touch_op, touch_id = -1, touch_x, touch_y;
static double touch_time = -1;
static int touch_x_error(Display *d, XErrorEvent *e) { (void)d; (void)e; return 0; }
static void touch_init(void)
{
    int ev, err, major = 2, minor = 2;
    unsigned char bits[4] = {0};
    XIEventMask mask = {XIAllMasterDevices, sizeof bits, bits};
    Display *d = window_visible ? XOpenDisplay(NULL) : NULL;
    if (!d) return;
    if (!XQueryExtension(d, "XWAYLAND", &touch_op, &ev, &err) ||           /* a real X server makes clicks of touches */
        !XQueryExtension(d, "XInputExtension", &touch_op, &ev, &err) ||
        XIQueryVersion(d, &major, &minor) != Success || major * 10 + minor < 22) {
        XCloseDisplay(d);
        return;
    }
    XISetMask(bits, XI_RawTouchBegin); XISetMask(bits, XI_RawTouchUpdate); XISetMask(bits, XI_RawTouchEnd);
    XISelectEvents(d, DefaultRootWindow(d), &mask, 1);
    XFlush(d);
    touch_dpy = d;
    fprintf(stderr, "[glhost] touch screen: raw events from Xwayland\n");
}
/* screen position to window position; 0 if another window lies on top there */
static int touch_in_window(double sx, double sy, int *x, int *y)
{
    Window root = DefaultRootWindow(touch_dpy), top = main_draw, parent = main_draw, r, hit = 0, c, *list;
    unsigned n;
    int (*old)(Display *, XErrorEvent *) = XSetErrorHandler(touch_x_error);      /* a window can vanish meanwhile */
    int rx = (int)sx, ry = (int)sy, ok = 1;
    while (ok && parent && parent != root) {
        top = parent;
        list = NULL;
        ok = XQueryTree(touch_dpy, top, &r, &parent, &list, &n);
        if (list) XFree(list);
    }
    ok = ok && XTranslateCoordinates(touch_dpy, root, root, rx, ry, &rx, &ry, &hit) && hit == top &&
         XTranslateCoordinates(touch_dpy, root, main_draw, rx, ry, x, y, &c);
    XSetErrorHandler(old);
    return ok;
}
static void poll_touch(void)
{
    static double sx, sy;
    while (touch_dpy && XPending(touch_dpy)) {
        XEvent e;
        XNextEvent(touch_dpy, &e);
        if (e.type != GenericEvent || e.xcookie.extension != touch_op || !XGetEventData(touch_dpy, &e.xcookie)) continue;
        XIRawEvent *t = e.xcookie.data;
        int type = e.xcookie.evtype, x, y;
        u32 dx, dy;
        if (type == XI_RawTouchBegin ? touch_id < 0 : t->detail == touch_id) {          /* one finger at a time */
            double *v = t->valuators.values;
            int has_x = t->valuators.mask_len > 0 && XIMaskIsSet(t->valuators.mask, 0);
            int has_y = t->valuators.mask_len > 0 && XIMaskIsSet(t->valuators.mask, 1);
            if (has_x) sx = *v++ * DisplayWidth(touch_dpy, DefaultScreen(touch_dpy)) / 65535;
            if (has_y) sy = *v * DisplayHeight(touch_dpy, DefaultScreen(touch_dpy)) / 65535;
            int in = touch_in_window(sx, sy, &x, &y) && window_to_display(x, y, &dx, &dy);
            if (in) { touch_x = (int)dx; touch_y = (int)dy; }
            if (type == XI_RawTouchBegin && in) {
                touch_id = t->detail;
                push_event(GB_EV_TOUCH_DOWN, dx, dy, 0);
            } else if (type == XI_RawTouchUpdate && in) push_event(GB_EV_TOUCH_MOVE, dx, dy, 0);
            else if (type == XI_RawTouchEnd) {           /* always let go, also outside the window */
                touch_id = -1;
                push_event(GB_EV_TOUCH_UP, (u32)touch_x, (u32)touch_y, 0);
            }
            if (in || type == XI_RawTouchEnd) touch_time = now();
        }
        XFreeEventData(touch_dpy, &e.xcookie);
    }
}
/* where the window does get clicks made from touches, they must not count twice */
static int touch_active(void) { poll_touch(); return touch_id >= 0 || (touch_time >= 0 && now() - touch_time < 0.3); }
#else
static void poll_touch(void) {}
static int touch_active(void) { return 0; }
#endif
static int mouse_down;
static void on_mouse(int button, int state, int x, int y)
{
    u32 dx, dy;
    if (!mouse_down && touch_active()) return;
    if (button != GLUT_LEFT_BUTTON || !window_to_display(x, y, &dx, &dy)) return;
    mouse_down = state == GLUT_DOWN;
    push_event(mouse_down ? GB_EV_TOUCH_DOWN : GB_EV_TOUCH_UP, dx, dy, 0);
}
static void on_drag(int x, int y)
{
    u32 dx, dy;
    if (mouse_down && window_to_display(x, y, &dx, &dy)) push_event(GB_EV_TOUCH_MOVE, dx, dy, 0);
}

static double json_number(const char *json, const char *key, int *found)
{
    const char *p = strstr(json, key);
    char *end;
    double v;
    if (!p || !(p = strchr(p + strlen(key), ':'))) return 0;
    v = strtod(p + 1, &end);
    if (end != p + 1) (*found)++;
    return v;
}
static u32 float_bits(float v) { u32 b; memcpy(&b, &v, 4); return b; }

/* position from <ctl>/gps.json {"lat": .., "lon": .., "speed": m/s, "course": degrees} (web UI): valid, lat*1e7,
 * lon*1e7, UTC s, ms, speed (IEEE float m/s), course (IEEE float degrees from true north), speed in knots*10,
 * course*10. The guest has no float helpers (see aeabi.c), so the floats are made here. Without "speed" and
 * "course" both come from how the position moved since the last change; a step faster than 100 m/s is a jump
 * (a new position from the web page), not travel, and a position that stays put for 3 s means standing still. */
static void gps(void)
{
    static double last_lat, last_lon, last_t, course;
    static double speed;
    static int have_last;
    u32 r[9] = {0};
    char buf[512];
    struct timespec ts;
    double now;
    FILE *f = fopen(ctl("gps.json"), "rb");
    timespec_get(&ts, TIME_UTC);
    now = ts.tv_sec + ts.tv_nsec / 1e9;
    if (f) {
        size_t n = fread(buf, 1, sizeof buf - 1, f);
        int found = 0, fs = 0, fc = 0;
        double lat, lon, s, c;
        fclose(f);
        buf[n] = 0;
        lat = json_number(buf, "\"lat\"", &found);
        lon = json_number(buf, "\"lon\"", &found);
        s = json_number(buf, "\"speed\"", &fs);
        c = json_number(buf, "\"course\"", &fc);
        if (found == 2 && lat >= -90 && lat <= 90 && lon >= -180 && lon <= 180) {
            r[0] = 1; r[1] = (u32)(int32_t)(lat * 1e7); r[2] = (u32)(int32_t)(lon * 1e7);
            if (!have_last || lat != last_lat || lon != last_lon) {
                if (have_last && now > last_t) {
                    double dn = (lat - last_lat) * 111320.0;                     /* metres north, east */
                    double de = (lon - last_lon) * 111320.0 * cos(lat * M_PI / 180);
                    double v = sqrt(dn * dn + de * de) / (now - last_t);
                    speed = v <= 100 ? v : 0;
                    if (speed > 0.5) course = fmod(atan2(de, dn) * 180 / M_PI + 360, 360);
                }
                last_lat = lat; last_lon = lon; last_t = now; have_last = 1;
            } else if (now - last_t > 3) speed = 0;
            if (fs && s >= 0) speed = s;
            if (fc && c >= 0 && c < 360) course = c;
        }
    }
    r[3] = (u32)ts.tv_sec; r[4] = (u32)(ts.tv_nsec / 1000000);
    r[5] = float_bits((float)speed); r[6] = float_bits((float)course);
    r[7] = (u32)lround(speed * 3600 / 1852 * 10); r[8] = (u32)lround(course * 10);
    reply_data(r, sizeof r);
}

/* ------------------------------------------------------------------------------------------------------------
 * GL execution
 * ------------------------------------------------------------------------------------------------------------ */
static unsigned char *rb_is_ds;                 /* host renderbuffer name -> has depth+stencil format */
static u32 rb_cap;

static GLenum tex_target(u32 t) { return t == 0x8D65 ? GL_TEXTURE_2D : t; }   /* TEXTURE_EXTERNAL_OES */

static void bind_buffer(u32 target, u32 guest)
{
    GLuint b = BUF(guest);
    if (target == GL_ARRAY_BUFFER) cl->array_buf = b;
    else if (target == GL_ELEMENT_ARRAY_BUFFER) cl->element_buf = b;
    glBindBuffer(target, b);
}
static void renderbuffer_storage(u32 target, u32 fmt, u32 w, u32 h)
{
    GLint rb = 0;
    GLenum f = fmt;
    switch (fmt) {
    case 0x81A5: case 0x81A6: case 0x8D48: case 0x88F0: f = GL_DEPTH24_STENCIL8_EXT; break;  /* DEPTH16/24, STENCIL8 */
    case 0x8056: case 0x8057: f = GL_RGBA8; break;                                           /* RGBA4, RGB5_A1 */
    case 0x8D62: f = GL_RGB8; break;                                                         /* RGB565 */
    }
    glGetIntegerv(GL_RENDERBUFFER_BINDING_EXT, &rb);
    if ((u32)rb >= rb_cap) {
        u32 n = rb_cap ? rb_cap : 4096;
        while (n <= (u32)rb) n *= 2;
        rb_is_ds = realloc(rb_is_ds, n);
        memset(rb_is_ds + rb_cap, 0, n - rb_cap);
        rb_cap = n;
    }
    rb_is_ds[rb] = f == GL_DEPTH24_STENCIL8_EXT;
    glRenderbufferStorageEXT(target, f, w, h);
}
static void framebuffer_renderbuffer(u32 target, u32 attachment, u32 rbtarget, u32 guest)
{
    GLuint rb = RBO(guest);
    /* depth and stencil both come from one packed depth-stencil buffer here */
    if (attachment == GL_DEPTH_ATTACHMENT_EXT || attachment == GL_STENCIL_ATTACHMENT_EXT) {
        glFramebufferRenderbufferEXT(target, GL_DEPTH_ATTACHMENT_EXT, rbtarget, rb);
        glFramebufferRenderbufferEXT(target, GL_STENCIL_ATTACHMENT_EXT, rbtarget, rb);
    } else {
        glFramebufferRenderbufferEXT(target, attachment, rbtarget, rb);
    }
}

static void plain_call(u32 which, const u32 *a)
{
    switch (which) {
    case GB_P_glActiveTexture: glActiveTexture(a[0]); break;
    case GB_P_glBlendColor: glBlendColor(as_float(a[0]), as_float(a[1]), as_float(a[2]), as_float(a[3])); break;
    case GB_P_glBlendEquation: glBlendEquation(a[0]); break;
    case GB_P_glBlendEquationSeparate: glBlendEquationSeparate(a[0], a[1]); break;
    case GB_P_glBlendFunc: glBlendFunc(a[0], a[1]); break;
    case GB_P_glBlendFuncSeparate: glBlendFuncSeparate(a[0], a[1], a[2], a[3]); break;
    case GB_P_glClear: glClear(a[0]); break;
    case GB_P_glClearColor: glClearColor(as_float(a[0]), as_float(a[1]), as_float(a[2]), as_float(a[3])); break;
    case GB_P_glClearDepthf: glClearDepth(as_float(a[0])); break;
    case GB_P_glClearStencil: glClearStencil(a[0]); break;
    case GB_P_glColorMask: glColorMask(a[0] != 0, a[1] != 0, a[2] != 0, a[3] != 0); break;
    case GB_P_glCullFace: glCullFace(a[0]); break;
    case GB_P_glDepthFunc: glDepthFunc(a[0]); break;
    case GB_P_glDepthMask: glDepthMask(a[0] != 0); break;
    case GB_P_glDepthRangef: glDepthRange(as_float(a[0]), as_float(a[1])); break;
    case GB_P_glDisable: glDisable(a[0]); break;
    case GB_P_glEnable: glEnable(a[0]); break;
    case GB_P_glFrontFace: glFrontFace(a[0]); break;
    case GB_P_glHint: glHint(a[0], a[1]); break;
    case GB_P_glLineWidth: glLineWidth(as_float(a[0])); break;
    case GB_P_glPolygonOffset: glPolygonOffset(as_float(a[0]), as_float(a[1])); break;
    case GB_P_glSampleCoverage: glSampleCoverage(as_float(a[0]), a[1] != 0); break;
    case GB_P_glScissor: glScissor(a[0], a[1], a[2], a[3]); break;
    case GB_P_glViewport: glViewport(a[0], a[1], a[2], a[3]); break;
    case GB_P_glStencilFunc: glStencilFunc(a[0], a[1], a[2]); break;
    case GB_P_glStencilFuncSeparate: glStencilFuncSeparate(a[0], a[1], a[2], a[3]); break;
    case GB_P_glStencilMask: glStencilMask(a[0]); break;
    case GB_P_glStencilMaskSeparate: glStencilMaskSeparate(a[0], a[1]); break;
    case GB_P_glStencilOp: glStencilOp(a[0], a[1], a[2]); break;
    case GB_P_glStencilOpSeparate: glStencilOpSeparate(a[0], a[1], a[2], a[3]); break;
    case GB_P_glVertexAttrib4f: glVertexAttrib4f(a[0], as_float(a[1]), as_float(a[2]), as_float(a[3]), as_float(a[4])); break;
    case GB_P_glTexParameteri:
    case GB_P_glTexParameterf: {
        int v = which == GB_P_glTexParameterf ? (int)as_float(a[2]) : (int)a[2];
        if (a[1] == 0x84FE || a[1] == 0x84FF) break;             /* anisotropy: not used here */
        glTexParameteri(tex_target(a[0]), a[1], v);
        break; }
    case GB_P_glCopyTexImage2D: glCopyTexImage2D(tex_target(a[0]), a[1], a[2] == 0x80E1 ? GL_RGBA : a[2] /* BGRA: see glTexImage2D */, a[3], a[4], a[5], a[6], a[7]); break;
    case GB_P_glCopyTexSubImage2D: glCopyTexSubImage2D(tex_target(a[0]), a[1], a[2], a[3], a[4], a[5], a[6], a[7]); break;
    case GB_P_glGenerateMipmap: glGenerateMipmapEXT(tex_target(a[0])); break;
    case GB_P_glBindBuffer: bind_buffer(a[0], a[1]); break;
    case GB_P_glBindFramebuffer: glBindFramebufferEXT(a[0], FBO(a[1])); break;
    case GB_P_glBindRenderbuffer: glBindRenderbufferEXT(a[0], RBO(a[1])); break;
    case GB_P_glBindTexture: glBindTexture(tex_target(a[0]), TEX(a[1])); break;
    case GB_P_glUseProgram: glUseProgram(OBJ(a[0])); break;
    case GB_P_glAttachShader: glAttachShader(OBJ(a[0]), OBJ(a[1])); break;
    case GB_P_glDetachShader: glDetachShader(OBJ(a[0]), OBJ(a[1])); break;
    case GB_P_glCompileShader: {
        GLint ok = 0;
        glCompileShader(OBJ(a[0]));
        glGetShaderiv(OBJ(a[0]), GL_COMPILE_STATUS, &ok);
        if (!ok) {
            char log[2048];
            glGetShaderInfoLog(OBJ(a[0]), sizeof log, NULL, log);
            fprintf(stderr, "[glhost] pid %d: shader %u does not compile: %s\n", cl->pid, a[0], log);
        }
        break; }
    case GB_P_glLinkProgram: glLinkProgram(OBJ(a[0])); break;
    case GB_P_glFramebufferRenderbuffer: framebuffer_renderbuffer(a[0], a[1], a[2], a[3]); break;
    case GB_P_glFramebufferTexture2D: glFramebufferTexture2DEXT(a[0], a[1], tex_target(a[2]), TEX(a[3]), a[4]); break;
    case GB_P_glRenderbufferStorage: renderbuffer_storage(a[0], a[1], a[2], a[3]); break;
    case GB_P_glEnableVertexAttribArray: glEnableVertexAttribArray(a[0]); break;
    case GB_P_glDisableVertexAttribArray: glDisableVertexAttribArray(a[0]); break;
    case GB_P_glPixelStorei: glPixelStorei(a[0], a[1]); break;
    }
}

static void delete_names(u32 kind, u32 count, const u32 *names)
{
    u32 i;
    for (i = 0; i < count; i++) {
        GLuint h = name_get(kind, names[i]);
        if (!h || !names[i]) continue;
        switch (kind) {
        case GB_K_TEXTURE: glDeleteTextures(1, &h); break;
        case GB_K_BUFFER: glDeleteBuffers(1, &h); break;
        case GB_K_FRAMEBUFFER: glDeleteFramebuffersEXT(1, &h); break;
        case GB_K_RENDERBUFFER: glDeleteRenderbuffersEXT(1, &h); break;
        }
        name_set(kind, names[i], 0);
    }
}

static void uniform(const u32 *a)
{
    GLint loc = (GLint)a[0];
    GLsizei count = a[1];
    const void *v = a + 4;
    switch (a[2] | a[3] << 4) {
    case 0x01: glUniform1fv(loc, count, v); break;
    case 0x02: glUniform2fv(loc, count, v); break;
    case 0x03: glUniform3fv(loc, count, v); break;
    case 0x04: glUniform4fv(loc, count, v); break;
    case 0x11: glUniform1iv(loc, count, v); break;
    case 0x12: glUniform2iv(loc, count, v); break;
    case 0x13: glUniform3iv(loc, count, v); break;
    case 0x14: glUniform4iv(loc, count, v); break;
    }
}

static void read_pixels(const u32 *a)
{
    u32 w = a[2], h = a[3], tight = a[6];
    size_t gl_bytes, want;
    unsigned char *buf;
    GLint pbo = 0;
    if (w > 8192 || h > 8192) { reply_len = 0; return; }
    want = (size_t)tight * h;
    gl_bytes = ((size_t)w * 16 + 16) * h;        /* enough for any format GL may write */
    buf = calloc(1, gl_bytes > want ? gl_bytes : want);
    glGetIntegerv(GL_PIXEL_PACK_BUFFER_BINDING, &pbo);
    glBindBuffer(GL_PIXEL_PACK_BUFFER, 0);
    glPixelStorei(GL_PACK_ROW_LENGTH, 0); glPixelStorei(GL_PACK_SKIP_ROWS, 0); glPixelStorei(GL_PACK_SKIP_PIXELS, 0);
    glPixelStorei(GL_PACK_ALIGNMENT, 1);
    glReadPixels(a[0], a[1], w, h, a[4], a[5], buf);
    glBindBuffer(GL_PIXEL_PACK_BUFFER, pbo);
    reply_data(buf, (u32)want);
    free(buf);
}

static void swap(const u32 *a)
{
    cl->w = a[0]; cl->h = a[1];
    cl->x = (int)a[3]; cl->y = (int)a[4]; cl->z = (int)a[5]; cl->visible = (int)a[6]; cl->alpha = (int)(a[7] & 0x1ff); cl->opaque = (a[7] >> 8) & 1; cl->alpha &= 0xff;
    if (a[8] && a[9] && ((int)a[8] != disp_w || (int)a[9] != disp_h)) {           /* another screen type (features.py) */
        disp_w = a[8]; disp_h = a[9];
        if (window_visible) {                                                    /* the window takes its shape, within the PC's screen */
            int most = glutGet(GLUT_SCREEN_HEIGHT) * 85 / 100, h = most > 0 && disp_h > most ? most : disp_h;
            glutReshapeWindow(disp_w * h / disp_h, h);
        }
    }
    if (cl->multi) {
        GlWin *w = find_win(cl, a[2], a[0] && a[1]);
        cl->shown = 0;
        if (w && !(a[0] && a[1])) w->id = 0;             /* gone; its texture waits for the next window */
        else if (w) {
            w->x = cl->x; w->y = cl->y; w->w = a[0]; w->h = a[1]; w->z = cl->z; w->alpha = cl->alpha; w->opaque = cl->opaque; w->visible = cl->visible;
            if (cl->fw < (int)a[0] || cl->fh < (int)a[1]) { GLint fb = 0, t = 0, v[4];      /* larger than anything before: right from its next picture on */
                glGetIntegerv(GL_FRAMEBUFFER_BINDING_EXT, &fb); glGetIntegerv(GL_TEXTURE_BINDING_2D, &t); glGetIntegerv(GL_VIEWPORT, v);
                surface_size(cl, cl->fw > (int)a[0] ? cl->fw : (int)a[0], cl->fh > (int)a[1] ? cl->fh : (int)a[1]);
                glBindTexture(GL_TEXTURE_2D, t); glBindFramebufferEXT(GL_FRAMEBUFFER_EXT, fb); glViewport(v[0], v[1], v[2], v[3]); }
            take_picture(cl, w);
        }
    } else {
    cl->shown = a[0] && a[1]; cl->one = cl->shown ? a[2] : 0;
    if (cl->shown && (cl->fw < (int)a[0] || cl->fh < (int)a[1])) surface_size(cl, a[0], a[1]);   /* a smaller window uses a corner of it: making it smaller would lose the picture just drawn */
    }
    if (cl->logged++ < 3)
        fprintf(stderr, "[glhost] pid %d: window %ux%u at %d,%d z %d%s%s, display %dx%d\n", cl->pid, a[0], a[1],
                cl->x, cl->y, cl->z, cl->visible ? "" : " (hidden)", cl->opaque ? " opaque" : "", disp_w, disp_h);
    glFlush();
    present();
    reply_word(0);
}

static long log_budget = 64L << 20;

static void execute(u32 *w, u32 bytes)
{
    u32 *end = w + bytes / 4;
    reply_len = 0;
    cl = &clients[0];
    while (w < end) {
        u32 op = GB_OP(w[0]), n = GB_WORDS(w[0]), *a = w + 1;
        if (n > (u32)(end - w - 1)) {
            fprintf(stderr, "[glhost] malformed batch (op %u, %u words)\n", op, n);
            return;
        }
        w += 1 + n;
        switch (op) {
        case GB_CLIENT: select_client((int)a[0], n >= 2 ? (int)a[1] : 0); continue;
        case GB_CLIENTS: {
            u32 pids[MAX_CLIENTS], k = 0; int i;
            for (i = 1; i < MAX_CLIENTS; i++) if (clients[i].used && !clients[i].slot && &clients[i] != cl && k < 32) pids[k++] = clients[i].pid;
            reply_data(pids, k * 4);
            continue; }
        case GB_GONE: if (n >= 1) client_gone((int)a[0], n >= 2 ? (int)a[1] : 0); continue;
        case GB_GPS: gps(); continue;
        case GB_INPUT: {
            u32 k = nevents > 64 ? 64 : nevents;
            reply_data(events, k * 16);
            memmove(events, events + k * 4, (nevents - k) * 16);
            nevents -= k;
            continue; }
        case GB_LOG:
            if (log_budget > 0) {
                u32 len = a[0] > (n - 4) * 4 ? (n - 4) * 4 : a[0];
                log_budget -= fprintf(stderr, "[guest %d] %.*s %x %x %x\n", cl->pid, (int)len, (const char *)(a + 4),
                                      a[1], a[2], a[3]);
            }
            continue;
        case GB_RASTER: enter_main(); if (n >= 13) raster(a, n); continue;
        case GB_VDEC: enter_main(); reply_len = vdec_op(a, n, reply, sizeof reply); continue;
        }
        enter_client();
        if (op >= GB_PLAIN_BASE && op < GB_PLAIN_BASE + GB_P_COUNT) { plain_call(op - GB_PLAIN_BASE, a); continue; }
        switch (op) {
        case GB_SWAP: swap(a); break;
        case GB_WINDOWS:             /* the picture shown so far becomes the first window's own */
            if (cl == &clients[0] || cl->multi) break;
            cl->multi = 1;
            if (cl->shown && cl->one) { GlWin *w = find_win(cl, cl->one, 1); w->x = cl->x; w->y = cl->y; w->w = cl->w; w->h = cl->h; w->z = cl->z; w->alpha = cl->alpha; w->opaque = cl->opaque; w->visible = cl->visible; take_picture(cl, w); }
            cl->shown = 0;
            break;
        case GB_WINSTATE: {          /* the window manager showed, hid or restacked a process's GL window */
            int i;
            if (n < 3) break;
            for (i = 1; i < MAX_CLIENTS; i++)
                if (clients[i].used && clients[i].pid == (int)a[0] && clients[i].multi) {
                    GlWin *w = n >= 4 ? find_win(&clients[i], a[3], 0) : NULL;
                    if (w) { w->z = (int)a[1]; w->visible = (int)a[2]; if (n >= 7) { w->x = (int)a[4]; w->y = (int)a[5]; w->alpha = (int)(a[6] & 0xff); } enter_main(); present(); }
                } else if (clients[i].used && clients[i].pid == (int)a[0]) {
                    clients[i].z = (int)a[1]; clients[i].visible = (int)a[2];
                    enter_main(); present();
                }
            break; }
        case GB_GEN: {
            u32 i, kind = a[0];
            for (i = 0; i < a[1] && i + 2 < n; i++) {
                GLuint h = 0;
                if (kind == GB_K_TEXTURE) glGenTextures(1, &h);
                else if (kind == GB_K_BUFFER) glGenBuffers(1, &h);
                else if (kind == GB_K_FRAMEBUFFER) glGenFramebuffersEXT(1, &h);
                else if (kind == GB_K_RENDERBUFFER) glGenRenderbuffersEXT(1, &h);
                name_set(kind, a[2 + i], h);
            }
            break; }
        case GB_DELETE: delete_names(a[0], a[1] < n - 2 ? a[1] : n - 2, a + 2); break;
        case GB_CREATE_SHADER: name_set(GB_K_PROGRAM, a[0], glCreateShader(a[1])); break;
        case GB_CREATE_PROGRAM: name_set(GB_K_PROGRAM, a[0], glCreateProgram()); break;
        case GB_DELETE_OBJECT: {
            GLuint h = OBJ(a[0]);
            if (h) { if (glIsShader(h)) glDeleteShader(h); else glDeleteProgram(h); }
            name_set(GB_K_PROGRAM, a[0], 0);
            break; }
        case GB_BUFFER_DATA: glBufferData(a[0], a[1], NULL, a[2]); break;
        case GB_BUFFER_SUB: glBufferSubData(a[0], a[1], a[2], a + 3); break;
        case GB_TEX_IMAGE: {
            GLint ifmt = a[2] == 0x80E1 ? GL_RGBA : (GLint)a[2];     /* BGRA as internal format -> RGBA */
            glPixelStorei(GL_UNPACK_ALIGNMENT, 1);                   /* rows arrive tightly packed */
            glTexImage2D(tex_target(a[0]), a[1], ifmt, a[3], a[4], 0, a[5], a[6], a[7] ? (void *)(a + 8) : NULL);
            break; }
        case GB_TEX_SUB:
            glPixelStorei(GL_UNPACK_ALIGNMENT, 1);
            glTexSubImage2D(tex_target(a[0]), a[1], a[2], a[3], a[4], a[5], a[6], a[7], a + 9);
            break;
        case GB_SHADER_SOURCE: {
            GLint len;
            char *text = translate_shader((const char *)(a + 2), a[1], &len);
            const GLchar *src = text;
            glShaderSource(OBJ(a[0]), 1, &src, &len);
            free(text);
            break; }
        case GB_BIND_ATTRIB: {
            char name[256];
            u32 len = a[2] > 255 ? 255 : a[2];
            memcpy(name, a + 3, len); name[len] = 0;
            glBindAttribLocation(OBJ(a[0]), a[1], name);
            break; }
        case GB_UNIFORM: uniform(a); break;
        case GB_UNIFORM_MATRIX: {
            const GLfloat *v = (const GLfloat *)(a + 4);
            if (a[2] == 2) glUniformMatrix2fv(a[0], a[1], a[3] != 0, v);
            else if (a[2] == 3) glUniformMatrix3fv(a[0], a[1], a[3] != 0, v);
            else glUniformMatrix4fv(a[0], a[1], a[3] != 0, v);
            break; }
        case GB_ATTRIB_OFFSET:
            /* an offset into the bound array buffer; without one it would be read as a host pointer */
            if (cl->array_buf) glVertexAttribPointer(a[0], a[1], a[2], a[3] != 0, a[4], (const void *)(uintptr_t)a[5]);
            break;
        case GB_ATTRIB_DATA: {
            u32 i = a[0];
            if (i >= 16) break;
            if (!cl->attr_vbo[i]) glGenBuffers(1, &cl->attr_vbo[i]);
            glBindBuffer(GL_ARRAY_BUFFER, cl->attr_vbo[i]);
            glBufferData(GL_ARRAY_BUFFER, a[5], a + 6, GL_STREAM_DRAW);
            glVertexAttribPointer(i, a[1], a[2], a[3] != 0, a[4], NULL);
            glBindBuffer(GL_ARRAY_BUFFER, cl->array_buf);
            break; }
        case GB_DRAW_ARRAYS: glDrawArrays(a[0], a[1], a[2]); break;
        case GB_DRAW_ELEMENTS: glDrawElements(a[0], a[1], a[2], (const void *)(uintptr_t)a[3]); break;
        case GB_DRAW_INDEXED:
            if (!cl->index_vbo) glGenBuffers(1, &cl->index_vbo);
            glBindBuffer(GL_ELEMENT_ARRAY_BUFFER, cl->index_vbo);
            glBufferData(GL_ELEMENT_ARRAY_BUFFER, a[3], a + 4, GL_STREAM_DRAW);
            glDrawElements(a[0], a[1], a[2], NULL);
            glBindBuffer(GL_ELEMENT_ARRAY_BUFFER, cl->element_buf);
            break;
        case GB_UNIFORM_LOC:
        case GB_ATTRIB_LOC: {
            char name[256];
            u32 len = a[1] > 255 ? 255 : a[1];
            memcpy(name, a + 2, len); name[len] = 0;
            reply_word(op == GB_UNIFORM_LOC ? (u32)glGetUniformLocation(OBJ(a[0]), name)
                                            : (u32)glGetAttribLocation(OBJ(a[0]), name));
            break; }
        case GB_SHADER_IV: { GLint v = 0; glGetShaderiv(OBJ(a[0]), a[1], &v); reply_word(v); break; }
        case GB_PROGRAM_IV: { GLint v = 0; glGetProgramiv(OBJ(a[0]), a[1], &v); reply_word(v); break; }
        case GB_SHADER_LOG:
        case GB_PROGRAM_LOG: {
            static char text[16384];
            GLsizei len = 0;
            if (op == GB_SHADER_LOG) glGetShaderInfoLog(OBJ(a[0]), sizeof text, &len, text);
            else glGetProgramInfoLog(OBJ(a[0]), sizeof text, &len, text);
            reply_data(text, len);
            break; }
        case GB_ACTIVE: {
            u32 r[2 + 64];
            GLsizei len = 0;
            GLint size = 0;
            GLenum type = 0;
            char *name = (char *)(r + 2);
            if (a[0]) glGetActiveUniform(OBJ(a[1]), a[2], 255, &len, &size, &type, name);
            else glGetActiveAttrib(OBJ(a[1]), a[2], 255, &len, &size, &type, name);
            r[0] = size; r[1] = type;
            reply_data(r, 8 + len);
            break; }
        case GB_GET: {
            u32 r[16] = {0};
            int i;
            if (a[1] == 1) { GLfloat v[16] = {0}; glGetFloatv(a[0], v); memcpy(r, v, sizeof v); }
            else if (a[1] == 2) { GLboolean v[16] = {0}; glGetBooleanv(a[0], v); for (i = 0; i < 16; i++) r[i] = v[i]; }
            else { GLint v[16] = {0}; glGetIntegerv(a[0], v); memcpy(r, v, sizeof v); }
            reply_data(r, sizeof r);
            break; }
        case GB_READ_PIXELS: read_pixels(a); break;
        case GB_FB_STATUS: reply_word(glCheckFramebufferStatusEXT(a[0])); break;
        case GB_ATTACHED: {
            GLuint ids[32];
            GLsizei count = 0;
            u32 r[33], i, g;
            glGetAttachedShaders(OBJ(a[0]), a[1] > 32 ? 32 : a[1], &count, ids);
            r[0] = count;
            for (i = 0; i < (u32)count; i++) {          /* host -> guest names */
                r[1 + i] = 0;
                Client *o = owner(GB_K_PROGRAM);
                for (g = 1; g < o->ncap[GB_K_PROGRAM]; g++)
                    if (o->names[GB_K_PROGRAM][g] == ids[i]) { r[1 + i] = g; break; }
            }
            reply_data(r, 4 + 4 * count);
            break; }
        default:
            fprintf(stderr, "[glhost] unknown op %u\n", op);
        }
    }
}

/* ------------------------------------------------------------------------------------------------------------
 * Socket and main loop
 * ------------------------------------------------------------------------------------------------------------ */
static int listen_fd = -1, guest_fd = -1;
static u32 *request;
static u32 request_cap;

static int io_all(int fd, void *buf, size_t n, int out)
{
    char *p = buf;
    while (n) {
        ssize_t r = out ? send(fd, p, n, 0) : recv(fd, p, n, 0);
        if (r <= 0) return -1;
        p += r; n -= r;
    }
    return 0;
}
static void drop_guest(const char *why)
{
    fprintf(stderr, "[glhost] guest %s\n", why);
    CLOSESOCK(guest_fd);
    guest_fd = -1;
}
/* one request: [u32 length][batch] -> [u32 length][reply] */
static void serve_one(void)
{
    u32 len, out;
    if (io_all(guest_fd, &len, 4, 0)) { drop_guest("disconnected"); return; }
    if (len > (64u << 20)) { drop_guest("sent an oversized batch"); return; }
    if (len > request_cap) {
        request_cap = len + 4096;
        request = realloc(request, request_cap);
    }
    if (io_all(guest_fd, request, len, 0)) { drop_guest("disconnected"); return; }
    execute(request, len);
    out = reply_len;
    if (io_all(guest_fd, &out, 4, 1) || io_all(guest_fd, reply, out, 1)) drop_guest("disconnected");
}

static void idle(void)
{
    static double last_poll;
    double start = now();
    if (need_present) present();
    if (start - last_poll > 0.008) {
        last_poll = start;
        poll_input();
        poll_touch();
        screenshot();
        if (frame_pending) export_frame();
    }
    /* The guest CPU waits for each reply, so keep serving while requests come in rather than returning to GLUT. */
    do {
        struct pollfd pf[2];
        int n = 1;
        pf[0].fd = listen_fd; pf[0].events = POLLIN;
        if (guest_fd >= 0) { pf[1].fd = guest_fd; pf[1].events = POLLIN; n = 2; }
        if (poll(pf, n, frame_pending ? 1 : 4) <= 0) return;
        if (pf[0].revents & POLLIN) {
            int fd = (int)accept(listen_fd, NULL, NULL);
            if (fd >= 0) {
                if (guest_fd >= 0) CLOSESOCK(guest_fd);
                guest_fd = fd;
#ifdef _WIN32
                { int on = 1; setsockopt(fd, IPPROTO_TCP, TCP_NODELAY, (const char *)&on, sizeof on); }
#endif
                fprintf(stderr, "[glhost] guest connected\n");
            }
        }
        if (n == 2 && (pf[1].revents & (POLLIN | POLLHUP))) serve_one();
    } while (now() - start < 0.008);
}

static void on_display(void) { need_present = 1; }
static void on_reshape(int w, int h) { win_w = w; win_h = h; need_present = 1; }

#ifdef _WIN32
static int open_frame_file(const char *path)
{
    HANDLE f = CreateFileA(path, GENERIC_READ | GENERIC_WRITE, FILE_SHARE_READ | FILE_SHARE_WRITE | FILE_SHARE_DELETE,
                           NULL, OPEN_ALWAYS, FILE_ATTRIBUTE_NORMAL, NULL), m;
    frame_len = 32 + (size_t)1920 * 1080 * 3;
    if (f == INVALID_HANDLE_VALUE) return -1;
    m = CreateFileMappingA(f, NULL, PAGE_READWRITE, 0, (DWORD)frame_len, NULL);   /* grows the file */
    CloseHandle(f);
    if (!m) return -1;
    frame_map = MapViewOfFile(m, FILE_MAP_ALL_ACCESS, 0, 0, frame_len);
    CloseHandle(m);
    return frame_map ? 0 : -1;
}
#else
static int open_frame_file(const char *path)
{
    int fd = open(path, O_RDWR | O_CREAT, 0644);
    frame_len = 32 + (size_t)1920 * 1080 * 3;
    if (fd < 0 || ftruncate(fd, frame_len)) return -1;
    frame_map = mmap(NULL, frame_len, PROT_READ | PROT_WRITE, MAP_SHARED, fd, 0);
    close(fd);
    if (frame_map == MAP_FAILED) { frame_map = NULL; return -1; }
    return 0;
}
#endif

int main(int argc, char **argv)
{
#ifdef _WIN32
    struct sockaddr_in sa = {.sin_family = AF_INET};
    WSADATA wsa;
    WSAStartup(MAKEWORD(2, 2), &wsa);
#else
    struct sockaddr_un sa = {.sun_family = AF_UNIX};
#endif
    const char *e;
    glutInit(&argc, argv);
    if ((e = getenv("GLHOST_SOCK"))) sock_path = e;
    if ((e = getenv("GLHOST_CTL"))) ctl_dir = e;
    if ((e = getenv("GLHOST_W"))) win_w = atoi(e);
    if ((e = getenv("GLHOST_H"))) win_h = atoi(e);
    if ((e = getenv("GLHOST_FRAME")) && open_frame_file(e)) fprintf(stderr, "[glhost] cannot map %s\n", e);
    /* the window with the unit's display: on request (GLHOST_SHOW=1); on Linux by default, as glhost runs there
       either on the user's desktop or on the virtual X server glhost.sh starts, which asks for none (GLHOST_SHOW=0) */
    e = getenv("GLHOST_SHOW");
#ifdef __linux__
    window_visible = !e || (*e && strcmp(e, "0"));
#else
    window_visible = e && *e && strcmp(e, "0");
#endif

    glutInitDisplayMode(GLUT_RGBA | GLUT_DOUBLE | GLUT_DEPTH | GLUT_STENCIL);
    glutInitWindowSize(win_w, win_h);
    glutCreateWindow("synemu3");
    glutDisplayFunc(on_display);
    glutReshapeFunc(on_reshape);
    glutIdleFunc(idle);
    glutMouseFunc(on_mouse);
    glutMotionFunc(on_drag);
    if (!window_visible) glutHideWindow();
    fprintf(stderr, "[glhost] %s / %s\n", glGetString(GL_RENDERER), glGetString(GL_VERSION));
#ifdef __APPLE__
    main_ctx = active_ctx = CGLGetCurrentContext();
    { GLint zero = 0; CGLSetParameter(main_ctx, kCGLCPSwapInterval, &zero); }
#elif defined(_WIN32)
    if (glewInit() != GLEW_OK) { fprintf(stderr, "[glhost] glewInit failed\n"); return 1; }
    main_ctx = active_ctx = wglGetCurrentContext();
    main_dc = wglGetCurrentDC();
#else
    main_ctx = active_ctx = glXGetCurrentContext();
    main_dpy = glXGetCurrentDisplay();
    main_draw = glXGetCurrentDrawable();
    touch_init();
#endif
    clients[0].used = 1; clients[0].visible = 1; clients[0].alpha = 255;
    surface_size(&clients[0], disp_w, disp_h);

#ifdef _WIN32
    {   /* GLHOST_SOCK = "tcp:127.0.0.1:PORT"; touch input comes through glinput.cmd */
        const char *colon = strrchr(sock_path, ':');
        sa.sin_port = htons((unsigned short)(colon ? atoi(colon + 1) : 18454));
        sa.sin_addr.s_addr = htonl(INADDR_LOOPBACK);
        listen_fd = (int)socket(AF_INET, SOCK_STREAM, 0);
        if (listen_fd >= 0) { int on = 1; setsockopt(listen_fd, IPPROTO_TCP, TCP_NODELAY, (const char *)&on, sizeof on); }
    }
#else
    snprintf(sa.sun_path, sizeof sa.sun_path, "%s", ctl("input.sock"));
    unlink(sa.sun_path);
    input_fd = socket(AF_UNIX, SOCK_DGRAM, 0);
    if (input_fd >= 0 && bind(input_fd, (struct sockaddr *)&sa, sizeof sa)) { close(input_fd); input_fd = -1; }

    snprintf(sa.sun_path, sizeof sa.sun_path, "%s", sock_path);
    unlink(sock_path);
    listen_fd = socket(AF_UNIX, SOCK_STREAM, 0);
#endif
    if (listen_fd < 0 || bind(listen_fd, (struct sockaddr *)&sa, sizeof sa) || listen(listen_fd, 1)) {
        perror("[glhost] socket");
        return 1;
    }
    fprintf(stderr, "[glhost] listening on %s\n", sock_path);
    glutMainLoop();
    return 0;
}
