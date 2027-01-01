/* SPDX-License-Identifier: GPL-2.0-or-later
 * EGL 1.4 for the guest. There is one display and one configuration (RGBA8888, depth 24, stencil 8, ES 2.0).
 * Contexts live on the host (one per guest process), so a context here is only a handle. A window surface is the
 * Screen window it was made for (screen.c); eglSwapBuffers hands the frame and the window's place on the display
 * to the host, which composes all windows. */
#include "scr.h"

extern const struct gl_entry { const char *name; void *fn; } gb_gl_entries[];
void glFinish(void); void glViewport(u32, u32, u32, u32); void glScissor(u32, u32, u32, u32);

enum {
    EGL_SUCCESS = 0x3000, EGL_NONE = 0x3038, EGL_WIDTH = 0x3057, EGL_HEIGHT = 0x3056, EGL_CONFIG_ID = 0x3028,
    EGL_DRAW = 0x3059, EGL_READ = 0x305A, EGL_OPENGL_ES_API = 0x30A0, EGL_BACK_BUFFER = 0x3084,
    EGL_RENDER_BUFFER = 0x3086, EGL_SWAP_BEHAVIOR = 0x3093, EGL_BUFFER_DESTROYED = 0x3095,
    EGL_CONTEXT_CLIENT_TYPE = 0x3097, EGL_CONTEXT_CLIENT_VERSION = 0x3098, EGL_CONDITION_SATISFIED = 0x30F6,
};

typedef struct { int window; sobj_t *win; u32 w, h, slot; } surface_t;      /* slot: the context that drew its last picture */

static void *current_display, *current_context;
static surface_t *draw_surface, *read_surface;
static u32 context_handles = 0x100, swaps, windows;
int scr_multi;                                      /* this process had two GL windows at a time */

void *eglGetDisplay(void *native) { return (void *)1; }
u32 eglInitialize(void *d, s32 *major, s32 *minor) { if (major) *major = 1; if (minor) *minor = 4; return 1; }
u32 eglTerminate(void *d) { return 1; }
u32 eglReleaseThread(void) { return 1; }
u32 eglBindAPI(u32 api) { return 1; }
u32 eglQueryAPI(void) { return EGL_OPENGL_ES_API; }
static u32 egl_error = EGL_SUCCESS;
u32 eglGetError(void) { u32 e = egl_error; egl_error = EGL_SUCCESS; return e; }
u32 eglWaitClient(void) { glFinish(); return 1; }
u32 eglWaitGL(void) { glFinish(); return 1; }
u32 eglWaitNative(s32 engine) { return 1; }
u32 eglSwapInterval(void *d, s32 interval) { return 1; }
u32 eglCopyBuffers(void *d, void *s, void *pixmap) { return 1; }
u32 eglSurfaceAttrib(void *d, void *s, s32 a, s32 v) { return 1; }

const char *eglQueryString(void *d, s32 name)
{
    switch (name) {
    case 0x3053: return "Imagination Technologies";                 /* VENDOR */
    case 0x3054: return "1.4 build 1.10@2359963";                  /* VERSION */
    case 0x3055: return "EGL_KHR_image EGL_KHR_image_base EGL_KHR_gl_texture_2D_image EGL_KHR_fence_sync";
    case 0x308D: return "OpenGL_ES";                                /* CLIENT_APIS */
    }
    return "";
}

static s32 config_value(s32 attr)
{
    switch (attr) {
    case 0x3020: return 32;                                         /* BUFFER_SIZE */
    case 0x3021: case 0x3022: case 0x3023: case 0x3024: return 8;  /* ALPHA, BLUE, GREEN, RED sizes */
    case 0x3025: return 24;                                         /* DEPTH_SIZE */
    case 0x3026: return 8;                                          /* STENCIL_SIZE */
    case 0x3027: case 0x3034: return EGL_NONE;                      /* CONFIG_CAVEAT, TRANSPARENT_TYPE */
    case EGL_CONFIG_ID: return 1;
    case 0x302A: case 0x302C: return 4096;                          /* MAX_PBUFFER_HEIGHT / WIDTH */
    case 0x302B: return 4096 * 4096;                                /* MAX_PBUFFER_PIXELS */
    case 0x302E: return 8;                                          /* NATIVE_VISUAL_ID: SCREEN_FORMAT_RGBA8888 */
    case 0x3033: return 0x5;                                        /* SURFACE_TYPE: WINDOW | PBUFFER */
    case 0x3039: case 0x303A: return 1;                             /* BIND_TO_TEXTURE_RGB / RGBA */
    case 0x303C: return 1;                                          /* MAX_SWAP_INTERVAL */
    case 0x303F: return 0x308E;                                     /* COLOR_BUFFER_TYPE: RGB_BUFFER */
    case 0x3040: case 0x3042: return 0x4;                           /* RENDERABLE_TYPE, CONFORMANT: ES2 */
    }
    return 0;
}
u32 eglGetConfigAttrib(void *d, void *cfg, s32 attr, s32 *value) { if (value) *value = config_value(attr); return 1; }
u32 eglGetConfigs(void *d, void **cfgs, s32 size, s32 *num)
{
    if (cfgs && size > 0) cfgs[0] = (void *)1;
    if (num) *num = 1;
    return 1;
}
u32 eglChooseConfig(void *d, const s32 *attrs, void **cfgs, s32 size, s32 *num) { return eglGetConfigs(d, cfgs, size, num); }

static void context_gone(gb_ctx_t *c)
{
    u32 *p;
    if (!c->slot) return;                           /* the first one keeps the objects of all */
    gb_lock(); gb_as(0); p = gb_put(GB_GONE, 2); p[0] = (u32)getpid(); p[1] = c->slot; gb_flush(); gb_unlock();
    free(c);
}
void *eglCreateContext(void *d, void *cfg, void *share, const s32 *attrs)
{
    const s32 *a;                       /* the chip (SGX544) has OpenGL ES 2: its driver refuses contexts of a later version */
    for (a = attrs; a && a[0] != 0x3038 /* EGL_NONE */; a += 2) if (a[0] == EGL_CONTEXT_CLIENT_VERSION && a[1] > 2) { egl_error = 0x3005 /* EGL_BAD_CONFIG */; return 0; }
    if (gb_separate) {
        gb_ctx_t *c = gb_ctx_new();
        if (c) { scr_multi = 1; gb_lock(); gb_as(c->slot); gb_put(GB_WINDOWS, 0); gb_unlock(); }
        return c;
    }
    return (void *)++context_handles;
}
u32 eglDestroyContext(void *d, void *ctx)
{
    if (gb_separate) { gb_ctx_t *c = (gb_ctx_t *)ctx; if (c) { if (c->threads) c->dead = 1; else context_gone(c); } return 1; }
    if (ctx == current_context) current_context = 0;
    return 1;
}
u32 eglQueryContext(void *d, void *ctx, s32 attr, s32 *value)
{
    if (!value) return 1;
    switch (attr) {
    case EGL_CONFIG_ID: *value = 1; break;
    case EGL_CONTEXT_CLIENT_VERSION: *value = 2; break;
    case EGL_CONTEXT_CLIENT_TYPE: *value = EGL_OPENGL_ES_API; break;
    case EGL_RENDER_BUFFER: *value = EGL_BACK_BUFFER; break;
    default: *value = 0;
    }
    return 1;
}

static surface_t *new_surface(int window, sobj_t *win, u32 w, u32 h)
{
    surface_t *s = (surface_t *)calloc(1, sizeof(surface_t));
    if (!s) return NULL;
    s->window = window; s->win = win; s->w = w; s->h = h; s->slot = (u32)-1;
    if (window) scr_win_size(win, &s->w, &s->h);
    return s;
}
void *eglCreateWindowSurface(void *d, void *cfg, void *win, const s32 *attrs)
{
    surface_t *s = new_surface(1, (sobj_t *)win, 0, 0);
    if (s && ++windows == 2 && !scr_multi) { scr_multi = 1; gb_lock(); gb_put(GB_WINDOWS, 0); gb_flush(); gb_unlock(); }
    if (s && win) ((sobj_t *)win)->gl = 1;
    if (s) gb_logv("eglCreateWindowSurface", (u32)win, s->w, s->h);
    return s;
}
void *eglCreatePbufferSurface(void *d, void *cfg, const s32 *attrs)
{
    u32 i, w = 1, h = 1;
    for (i = 0; attrs && attrs[i] != EGL_NONE && i < 64; i += 2) {
        if (attrs[i] == EGL_WIDTH) w = attrs[i + 1];
        if (attrs[i] == EGL_HEIGHT) h = attrs[i + 1];
    }
    return new_surface(0, NULL, w, h);
}
void *eglCreatePixmapSurface(void *d, void *cfg, void *pixmap, const s32 *attrs) { return new_surface(0, NULL, 1, 1); }

/* tell the host where a window surface is; w = 0 removes it from the display */
static void send_swap(u32 w, u32 h, sobj_t *win, u32 slot)
{
    s32 g[5] = {0, 0, 0, 0, 255};                  /* x, y, z order, visible, global alpha */
    u32 *p;
    const u32 *rep;
    if (win && w) scr_win_geom(win, g);
    gb_lock();
    gb_as(slot);
    p = gb_put(GB_SWAP, 10);
    p[0] = w; p[1] = h; p[2] = (u32)win;
    p[3] = g[0]; p[4] = g[1]; p[5] = g[2]; p[6] = g[3]; p[7] = g[4];
    p[8] = w ? DISP_W : 0; p[9] = w ? DISP_H : 0;
    gb_call(&rep);                                  /* waits for the host: paces the application */
    gb_unlock();
}

u32 eglDestroySurface(void *d, void *sv)
{
    surface_t *s = (surface_t *)sv;
    if (s && s->window) { if (windows) windows--; send_swap(0, 0, s->win, s->slot); }
    if (s == draw_surface) draw_surface = 0;
    if (s == read_surface) read_surface = 0;
    free(s);
    return 1;
}
u32 eglQuerySurface(void *d, void *sv, s32 attr, s32 *value)
{
    surface_t *s = (surface_t *)sv;
    if (!value) return 1;
    if (s && s->window) scr_win_size(s->win, &s->w, &s->h);
    switch (attr) {
    case EGL_WIDTH: *value = s ? s->w : DISP_W; break;
    case EGL_HEIGHT: *value = s ? s->h : DISP_H; break;
    case EGL_CONFIG_ID: *value = 1; break;
    case EGL_SWAP_BEHAVIOR: *value = EGL_BUFFER_DESTROYED; break;
    case EGL_RENDER_BUFFER: *value = EGL_BACK_BUFFER; break;
    default: *value = 0;
    }
    return 1;
}
u32 eglMakeCurrent(void *d, void *draw, void *read, void *ctx)
{
    if (gb_separate) {
        gb_ctx_t *was = gb_ctx(), *c = (gb_ctx_t *)ctx;
        int had = was->threads;
        if (had && was != c) { was->threads = 0; was->draw = was->read = 0; gb_ctx_set(NULL); if (was->dead) context_gone(was); }
        if (c) {
            surface_t *s = (surface_t *)draw;
            c->threads = 1; c->display = d; c->draw = draw; c->read = read;
            gb_ctx_set(c);
            if (c->used == 1 && s) { c->used = 2; if (s->window) scr_win_size(s->win, &s->w, &s->h); glViewport(0, 0, s->w, s->h); glScissor(0, 0, s->w, s->h); }
        }
        return 1;
    }
    current_display = d; current_context = ctx;
    draw_surface = (surface_t *)draw; read_surface = (surface_t *)read;
    return 1;
}
static gb_ctx_t *mine(void) { gb_ctx_t *c = gb_ctx(); return c->threads ? c : NULL; }
void *eglGetCurrentContext(void) { return gb_separate ? (void *)mine() : current_context; }
void *eglGetCurrentDisplay(void) { return gb_separate ? (mine() ? mine()->display : 0) : current_display; }
void *eglGetCurrentSurface(s32 which)
{
    if (gb_separate) { gb_ctx_t *c = mine(); return !c ? 0 : which == EGL_READ ? c->read : c->draw; }
    return which == EGL_READ ? (void *)read_surface : (void *)draw_surface;
}

u32 eglSwapBuffers(void *d, void *sv)
{
    surface_t *s = (surface_t *)sv;
    if (s && s->window) {
        u32 slot = gb_ctx()->slot;
        if (s->slot != (u32)-1 && slot != s->slot) send_swap(0, 0, s->win, s->slot);      /* drawn by another context so far */
        s->slot = slot;
        scr_win_size(s->win, &s->w, &s->h);
        send_swap(s->w, s->h, s->win, slot);
    } else {
        glFinish();                                 /* off-screen surface: nothing to show */
    }
    if (!(swaps & 127)) { gb_lock(); gb_reap(); gb_unlock(); }
    if (++swaps <= 3) gb_logv("eglSwapBuffers", swaps, s ? s->w : 0, s ? s->h : 0);
    return 1;
}

/* EGLImage and fences: accepted, not backed (no camera / video texture paths in use) */
static void *create_image(void *d, void *c, u32 target, void *buffer, const s32 *attrs) { return buffer ? buffer : (void *)1; }
static u32 destroy_image(void *d, void *image) { return 1; }
static void *create_sync(void *d, u32 type, const s32 *attrs) { return (void *)1; }
static u32 destroy_sync(void *d, void *sync) { return 1; }
static s32 client_wait_sync(void *d, void *sync, s32 flags, u64 timeout) { glFinish(); return EGL_CONDITION_SATISFIED; }

void *eglGetProcAddress(const char *name)
{
    u32 i;
    static const struct { const char *name; void *fn; } egl_ext[] = {
        {"eglCreateImageKHR", (void *)create_image}, {"eglDestroyImageKHR", (void *)destroy_image},
        {"eglCreateSyncKHR", (void *)create_sync}, {"eglDestroySyncKHR", (void *)destroy_sync},
        {"eglClientWaitSyncKHR", (void *)client_wait_sync},
    };
    for (i = 0; i < sizeof egl_ext / sizeof egl_ext[0]; i++)
        if (!strcmp(egl_ext[i].name, name)) return egl_ext[i].fn;
    for (i = 0; gb_gl_entries[i].name; i++)
        if (!strcmp(gb_gl_entries[i].name, name)) return gb_gl_entries[i].fn;
    gb_logv("eglGetProcAddress: unknown function", 0, 0, 0);
    gb_log(name);
    return 0;
}
