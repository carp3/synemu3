/* SPDX-License-Identifier: GPL-2.0-or-later
 * OpenGL ES 2.0 for the guest: every call is encoded for the host renderer (src/glhost) over the GL bridge.
 *
 * The guest is ARM soft-float ABI, so float arguments arrive in integer registers; they are passed through as
 * their bit patterns (u32) and converted on the host.
 *
 * State kept here (the host is not asked):
 *  - object names: allocated per process and kind, so glGen* needs no round trip;
 *  - bindings, active texture unit, vertex attribute arrays: client-side arrays (no buffer bound) are copied to
 *    the host at draw time, which needs the index range of the draw;
 *  - the contents of element array buffers, to find the largest index of an indexed draw with client arrays;
 *  - UNPACK/PACK_ALIGNMENT: pixel rows always cross the bridge tightly packed.
 */
#include "gb.h"

#define CHUNK (2u << 20)                         /* largest data piece in one record */

static u32 next_name[GB_K_COUNT];
/* the calling thread's context (gb.h) */
#define unit (gb_ctx()->unit)
#define tex2d (gb_ctx()->tex2d)
#define array_buf (gb_ctx()->array_buf)
#define element_buf (gb_ctx()->element_buf)
#define cur_fbo (gb_ctx()->cur_fbo)
#define cur_rbo (gb_ctx()->cur_rbo)
#define cur_prog (gb_ctx()->cur_prog)
#define unpack_align (gb_ctx()->unpack_align)
#define pack_align (gb_ctx()->pack_align)
#define ATTR attrib_t *attr = gb_ctx()->attr

typedef struct { u32 name, size; u8 *data; } shadow_t;   /* element array buffer contents */
static shadow_t *shadows[1024]; static u32 nshadows;      /* blocks of 64: what a thread has a pointer to never moves */
static volatile int shadow_lock;

static shadow_t *shadow(u32 name, int create)
{
    u32 i; shadow_t *r = NULL, *hole = NULL;
    if (!name) return NULL;
    while (__atomic_exchange_n(&shadow_lock, 1, __ATOMIC_ACQUIRE)) sched_yield();
    for (i = 0; i < nshadows && !r; i++) {
        shadow_t *s = &shadows[i / 64][i % 64];
        if (s->name == name) r = s;
        else if (!s->name && !hole) hole = s;
    }
    if (!r && create) {
        if (!hole && nshadows < 65536 && (shadows[nshadows / 64] = (shadow_t *)calloc(64, sizeof(shadow_t)))) {
            hole = shadows[nshadows / 64]; nshadows += 64;
        }
        if (hole) { hole->name = name; r = hole; }
    }
    __atomic_store_n(&shadow_lock, 0, __ATOMIC_RELEASE);
    return r;
}

static u32 type_bytes(u32 type)
{
    switch (type) {
    case 0x1400: case 0x1401: return 1;              /* BYTE, UNSIGNED_BYTE */
    case 0x1402: case 0x1403: case 0x140B: return 2; /* SHORT, UNSIGNED_SHORT, HALF_FLOAT */
    case 0x8D61: return 2;                           /* HALF_FLOAT_OES */
    default: return 4;
    }
}

static u32 pixel_bytes(u32 format, u32 type)
{
    u32 comps;
    switch (type) {
    case 0x8363: case 0x8033: case 0x8034: return 2;    /* packed 565 / 4444 / 5551 */
    case 0x84FA: return 4;                              /* UNSIGNED_INT_24_8 */
    }
    switch (format) {
    case 0x1906: case 0x1909: case 0x1902: comps = 1; break;  /* ALPHA, LUMINANCE, DEPTH_COMPONENT */
    case 0x190A: comps = 2; break;                            /* LUMINANCE_ALPHA */
    case 0x1907: comps = 3; break;                            /* RGB */
    default: comps = 4;                                       /* RGBA, BGRA */
    }
    return comps * type_bytes(type);
}

static u32 row_bytes(u32 w, u32 bpp, u32 align)
{
    return (w * bpp + align - 1) / align * align;
}

/* copy rows from a strided image into a tightly packed payload */
static void pack_rows(u32 *dst, const u8 *src, u32 tight, u32 stride, u32 rows)
{
    u8 *d = (u8 *)dst;
    u32 i;
    for (i = 0; i < rows; i++)
        memcpy(d + i * tight, src + i * stride, tight);
    if ((tight * rows) & 3)
        memset(d + tight * rows, 0, 4 - ((tight * rows) & 3));
}

/* ---- calls with scalar arguments ---- */
static void plain(u32 which, u32 n, const u32 *v)
{
    u32 *p;
    gb_lock();
    p = gb_put(GB_PLAIN_BASE + which, n);
    memcpy(p, v, n * 4);
    gb_unlock();
}
#define P1(f) void f(u32 a) { u32 v[1] = {a}; plain(GB_P_##f, 1, v); }
#define P2(f) void f(u32 a, u32 b) { u32 v[2] = {a, b}; plain(GB_P_##f, 2, v); }
#define P3(f) void f(u32 a, u32 b, u32 c) { u32 v[3] = {a, b, c}; plain(GB_P_##f, 3, v); }
#define P4(f) void f(u32 a, u32 b, u32 c, u32 d) { u32 v[4] = {a, b, c, d}; plain(GB_P_##f, 4, v); }
#define P5(f) void f(u32 a, u32 b, u32 c, u32 d, u32 e) { u32 v[5] = {a, b, c, d, e}; plain(GB_P_##f, 5, v); }
#define P8(f) void f(u32 a, u32 b, u32 c, u32 d, u32 e, u32 g, u32 h, u32 i) \
    { u32 v[8] = {a, b, c, d, e, g, h, i}; plain(GB_P_##f, 8, v); }
P4(glBlendColor) P1(glBlendEquation) P2(glBlendEquationSeparate) P2(glBlendFunc) P4(glBlendFuncSeparate)
P1(glClear) P4(glClearColor) P1(glClearDepthf) P1(glClearStencil) P4(glColorMask) P1(glCullFace) P1(glDepthFunc)
P1(glDepthMask) P2(glDepthRangef) P1(glDisable) P1(glEnable) P1(glFrontFace) P2(glHint) P1(glLineWidth)
P2(glPolygonOffset) P2(glSampleCoverage) P4(glScissor) P4(glViewport) P3(glStencilFunc) P4(glStencilFuncSeparate)
P1(glStencilMask) P2(glStencilMaskSeparate) P3(glStencilOp) P4(glStencilOpSeparate) P5(glVertexAttrib4f)
P3(glTexParameteri) P3(glTexParameterf) P8(glCopyTexImage2D) P8(glCopyTexSubImage2D) P1(glGenerateMipmap)
P2(glAttachShader) P2(glDetachShader) P1(glCompileShader) P1(glLinkProgram) P4(glFramebufferRenderbuffer)
P5(glFramebufferTexture2D) P4(glRenderbufferStorage)

void glActiveTexture(u32 t) { u32 v[1] = {t}; unit = (t - 0x84C0) & 31; plain(GB_P_glActiveTexture, 1, v); }
void glBindTexture(u32 target, u32 name)
{
    u32 v[2] = {target, name};
    if (target == 0x0DE1) tex2d[unit] = name;
    plain(GB_P_glBindTexture, 2, v);
}
void glBindBuffer(u32 target, u32 name)
{
    u32 v[2] = {target, name};
    if (target == 0x8892) array_buf = name;
    else if (target == 0x8893) element_buf = name;
    plain(GB_P_glBindBuffer, 2, v);
}
void glBindFramebuffer(u32 t, u32 name) { u32 v[2] = {t, name}; cur_fbo = name; plain(GB_P_glBindFramebuffer, 2, v); }
void glBindRenderbuffer(u32 t, u32 name) { u32 v[2] = {t, name}; cur_rbo = name; plain(GB_P_glBindRenderbuffer, 2, v); }
void glUseProgram(u32 name) { u32 v[1] = {name}; cur_prog = name; plain(GB_P_glUseProgram, 1, v); }
void glEnableVertexAttribArray(u32 i) { ATTR; u32 v[1] = {i}; if (i < 16) attr[i].on = 1; plain(GB_P_glEnableVertexAttribArray, 1, v); }
void glDisableVertexAttribArray(u32 i) { ATTR; u32 v[1] = {i}; if (i < 16) attr[i].on = 0; plain(GB_P_glDisableVertexAttribArray, 1, v); }
void glPixelStorei(u32 pname, u32 value)
{
    u32 v[2] = {pname, value};
    if (pname == 0x0CF5 || pname == 0x0D05) {        /* UNPACK_ALIGNMENT, PACK_ALIGNMENT: kept here */
        if (value == 1 || value == 2 || value == 4 || value == 8) {
            if (pname == 0x0CF5) unpack_align = value; else pack_align = value;
        }
        return;
    }
    plain(GB_P_glPixelStorei, 2, v);
}

/* ---- names ---- */
static void gen_names(u32 kind, s32 n, u32 *out)
{
    s32 i; u32 *p;
    if (n <= 0) return;
    gb_lock();
    p = gb_put(GB_GEN, 2 + n);
    p[0] = kind; p[1] = n;
    for (i = 0; i < n; i++) p[2 + i] = out[i] = ++next_name[kind];
    gb_unlock();
}
static void delete_names(u32 kind, s32 n, const u32 *names)
{
    s32 i; u32 *p;
    if (n <= 0) return;
    gb_lock();
    p = gb_put(GB_DELETE, 2 + n);
    p[0] = kind; p[1] = n;
    for (i = 0; i < n; i++) p[2 + i] = names[i];
    gb_unlock();
}
void glGenTextures(s32 n, u32 *o) { gen_names(GB_K_TEXTURE, n, o); }
void glGenBuffers(s32 n, u32 *o) { gen_names(GB_K_BUFFER, n, o); }
void glGenFramebuffers(s32 n, u32 *o) { gen_names(GB_K_FRAMEBUFFER, n, o); }
void glGenRenderbuffers(s32 n, u32 *o) { gen_names(GB_K_RENDERBUFFER, n, o); }
void glDeleteTextures(s32 n, const u32 *x) { delete_names(GB_K_TEXTURE, n, x); }
void glDeleteFramebuffers(s32 n, const u32 *x) { delete_names(GB_K_FRAMEBUFFER, n, x); }
void glDeleteRenderbuffers(s32 n, const u32 *x) { delete_names(GB_K_RENDERBUFFER, n, x); }
void glDeleteBuffers(s32 n, const u32 *x)
{
    s32 i;
    for (i = 0; i < n; i++) {
        shadow_t *s = shadow(x[i], 0);
        if (s) { free(s->data); memset(s, 0, sizeof *s); }
    }
    delete_names(GB_K_BUFFER, n, x);
}
static u32 create_object(u32 op, u32 type)
{
    u32 *p, name;
    gb_lock();
    name = ++next_name[GB_K_PROGRAM];
    p = gb_put(op, op == GB_CREATE_SHADER ? 2 : 1);
    p[0] = name;
    if (op == GB_CREATE_SHADER) p[1] = type;
    gb_unlock();
    return name;
}
u32 glCreateShader(u32 type) { return create_object(GB_CREATE_SHADER, type); }
u32 glCreateProgram(void) { return create_object(GB_CREATE_PROGRAM, 0); }
static void delete_object(u32 name) { u32 *p; if (!name) return; gb_lock(); p = gb_put(GB_DELETE_OBJECT, 1); p[0] = name; gb_unlock(); }
void glDeleteShader(u32 name) { delete_object(name); }
void glDeleteProgram(u32 name) { delete_object(name); }

void glFinish(void) { gb_lock(); gb_flush(); gb_unlock(); }
void glFlush(void) { glFinish(); }

/* ---- buffers ---- */
static void buffer_pieces(u32 target, u32 offset, u32 size, const u8 *data)
{
    u32 done = 0, *p;
    while (done < size) {
        u32 n = size - done > CHUNK ? CHUNK : size - done;
        gb_lock();
        p = gb_put(GB_BUFFER_SUB, 3 + GB_PAD(n));
        p[0] = target; p[1] = offset + done; p[2] = n;
        gb_bytes(p + 3, data + done, n);
        gb_unlock();
        done += n;
    }
}
void glBufferData(u32 target, s32 size, const void *data, u32 usage)
{
    u32 *p;
    if (size < 0) return;
    if (target == 0x8893) {
        shadow_t *s = shadow(element_buf, 1);
        if (s) {
            free(s->data);
            s->data = (u8 *)malloc(size ? size : 1);
            s->size = s->data ? size : 0;
            if (s->data) { if (data) memcpy(s->data, data, size); else memset(s->data, 0, size); }
        }
    }
    gb_lock();
    p = gb_put(GB_BUFFER_DATA, 3);
    p[0] = target; p[1] = size; p[2] = usage;
    gb_unlock();
    if (data) buffer_pieces(target, 0, size, (const u8 *)data);
}
void glBufferSubData(u32 target, s32 offset, s32 size, const void *data)
{
    if (size <= 0 || offset < 0 || !data) return;
    if (target == 0x8893) {
        shadow_t *s = shadow(element_buf, 0);
        if (s && s->data && (u32)(offset + size) <= s->size) memcpy(s->data + offset, data, size);
    }
    buffer_pieces(target, offset, size, (const u8 *)data);
}

/* ---- textures ---- */
void glTexSubImage2D(u32 target, s32 level, s32 x, s32 y, s32 w, s32 h, u32 fmt, u32 type, const void *pixels)
{
    u32 bpp = pixel_bytes(fmt, type), tight = w * bpp, stride, step, done = 0, *p;
    if (!pixels || w <= 0 || h <= 0) return;
    stride = row_bytes(w, bpp, unpack_align);
    step = tight ? CHUNK / tight : (u32)h;
    if (step < 1) step = 1;
    while (done < (u32)h) {
        u32 rows = h - done > step ? step : h - done;
        gb_lock();
        p = gb_put(GB_TEX_SUB, 9 + GB_PAD(tight * rows));
        p[0] = target; p[1] = level; p[2] = x; p[3] = y + done; p[4] = w; p[5] = rows; p[6] = fmt; p[7] = type;
        p[8] = tight * rows;
        pack_rows(p + 9, (const u8 *)pixels + stride * done, tight, stride, rows);
        gb_unlock();
        done += rows;
    }
}
void glTexImage2D(u32 target, s32 level, s32 ifmt, s32 w, s32 h, s32 border, u32 fmt, u32 type, const void *pixels)
{
    u32 bpp = pixel_bytes(fmt, type), tight = w * bpp, total = tight * h, inline_data, *p;
    inline_data = pixels && total <= CHUNK;
    gb_lock();
    p = gb_put(GB_TEX_IMAGE, 8 + (inline_data ? GB_PAD(total) : 0));
    p[0] = target; p[1] = level; p[2] = ifmt; p[3] = w; p[4] = h; p[5] = fmt; p[6] = type;
    p[7] = inline_data ? total : 0;
    if (inline_data) pack_rows(p + 8, (const u8 *)pixels, tight, row_bytes(w, bpp, unpack_align), h);
    gb_unlock();
    if (pixels && !inline_data) glTexSubImage2D(target, level, 0, 0, w, h, fmt, type, pixels);
}
void glTexParameteriv(u32 t, u32 pn, const s32 *v) { glTexParameteri(t, pn, v[0]); }
void glTexParameterfv(u32 t, u32 pn, const u32 *v) { glTexParameterf(t, pn, v[0]); }
void glCompressedTexImage2D(u32 t, s32 l, u32 f, s32 w, s32 h, s32 b, s32 n, const void *d) { gb_logv("glCompressedTexImage2D: not supported", f, w, h); }
void glCompressedTexSubImage2D(u32 t, s32 l, s32 x, s32 y, s32 w, s32 h, u32 f, s32 n, const void *d) {}

/* ---- shaders and programs ---- */
void glShaderSource(u32 shader, s32 count, const char *const *str, const s32 *len)
{
    s32 i; u32 total = 0, *p; u8 *d;
    for (i = 0; i < count; i++) total += (len && len[i] >= 0) ? (u32)len[i] : (u32)strlen(str[i]);
    gb_lock();
    p = gb_put(GB_SHADER_SOURCE, 2 + GB_PAD(total));
    p[0] = shader; p[1] = total;
    d = (u8 *)(p + 2);
    for (i = 0; i < count; i++) {
        u32 n = (len && len[i] >= 0) ? (u32)len[i] : (u32)strlen(str[i]);
        memcpy(d, str[i], n); d += n;
    }
    if (total & 3) memset(d, 0, 4 - (total & 3));
    gb_unlock();
}
void glShaderBinary(s32 n, const u32 *sh, u32 fmt, const void *bin, s32 len) { gb_logv("glShaderBinary: not supported", fmt, len, 0); }
void glReleaseShaderCompiler(void) {}
void glValidateProgram(u32 prog) {}
void glBindAttribLocation(u32 prog, u32 index, const char *name)
{
    u32 n = strlen(name), *p;
    gb_lock();
    p = gb_put(GB_BIND_ATTRIB, 3 + GB_PAD(n));
    p[0] = prog; p[1] = index; p[2] = n;
    gb_bytes(p + 3, name, n);
    gb_unlock();
}

/* ---- uniforms ---- */
static void uniform(s32 loc, s32 count, u32 comps, u32 is_int, const void *v)
{
    u32 *p, n = count * comps;
    if (count <= 0) return;
    gb_lock();
    p = gb_put(GB_UNIFORM, 4 + n);
    p[0] = loc; p[1] = count; p[2] = comps; p[3] = is_int;
    memcpy(p + 4, v, n * 4);
    gb_unlock();
}
static void uniform_matrix(s32 loc, s32 count, u32 transpose, u32 dim, const void *v)
{
    u32 *p, n = count * dim * dim;
    if (count <= 0) return;
    gb_lock();
    p = gb_put(GB_UNIFORM_MATRIX, 4 + n);
    p[0] = loc; p[1] = count; p[2] = dim; p[3] = transpose;
    memcpy(p + 4, v, n * 4);
    gb_unlock();
}
void glUniform1fv(s32 l, s32 c, const void *v) { uniform(l, c, 1, 0, v); }
void glUniform2fv(s32 l, s32 c, const void *v) { uniform(l, c, 2, 0, v); }
void glUniform3fv(s32 l, s32 c, const void *v) { uniform(l, c, 3, 0, v); }
void glUniform4fv(s32 l, s32 c, const void *v) { uniform(l, c, 4, 0, v); }
void glUniform1iv(s32 l, s32 c, const void *v) { uniform(l, c, 1, 1, v); }
void glUniform2iv(s32 l, s32 c, const void *v) { uniform(l, c, 2, 1, v); }
void glUniform3iv(s32 l, s32 c, const void *v) { uniform(l, c, 3, 1, v); }
void glUniform4iv(s32 l, s32 c, const void *v) { uniform(l, c, 4, 1, v); }
void glUniform1f(s32 l, u32 x) { uniform(l, 1, 1, 0, &x); }
void glUniform2f(s32 l, u32 x, u32 y) { u32 v[2] = {x, y}; uniform(l, 1, 2, 0, v); }
void glUniform3f(s32 l, u32 x, u32 y, u32 z) { u32 v[3] = {x, y, z}; uniform(l, 1, 3, 0, v); }
void glUniform4f(s32 l, u32 x, u32 y, u32 z, u32 w) { u32 v[4] = {x, y, z, w}; uniform(l, 1, 4, 0, v); }
void glUniform1i(s32 l, s32 x) { uniform(l, 1, 1, 1, &x); }
void glUniform2i(s32 l, s32 x, s32 y) { s32 v[2] = {x, y}; uniform(l, 1, 2, 1, v); }
void glUniform3i(s32 l, s32 x, s32 y, s32 z) { s32 v[3] = {x, y, z}; uniform(l, 1, 3, 1, v); }
void glUniform4i(s32 l, s32 x, s32 y, s32 z, s32 w) { s32 v[4] = {x, y, z, w}; uniform(l, 1, 4, 1, v); }
void glUniformMatrix2fv(s32 l, s32 c, u32 t, const void *v) { uniform_matrix(l, c, t, 2, v); }
void glUniformMatrix3fv(s32 l, s32 c, u32 t, const void *v) { uniform_matrix(l, c, t, 3, v); }
void glUniformMatrix4fv(s32 l, s32 c, u32 t, const void *v) { uniform_matrix(l, c, t, 4, v); }

#define ONE 0x3f800000u
void glVertexAttrib1f(u32 i, u32 x) { glVertexAttrib4f(i, x, 0, 0, ONE); }
void glVertexAttrib2f(u32 i, u32 x, u32 y) { glVertexAttrib4f(i, x, y, 0, ONE); }
void glVertexAttrib3f(u32 i, u32 x, u32 y, u32 z) { glVertexAttrib4f(i, x, y, z, ONE); }
void glVertexAttrib1fv(u32 i, const u32 *v) { glVertexAttrib4f(i, v[0], 0, 0, ONE); }
void glVertexAttrib2fv(u32 i, const u32 *v) { glVertexAttrib4f(i, v[0], v[1], 0, ONE); }
void glVertexAttrib3fv(u32 i, const u32 *v) { glVertexAttrib4f(i, v[0], v[1], v[2], ONE); }
void glVertexAttrib4fv(u32 i, const u32 *v) { glVertexAttrib4f(i, v[0], v[1], v[2], v[3]); }

/* ---- vertex arrays and drawing ---- */
void glVertexAttribPointer(u32 i, s32 size, u32 type, u32 norm, s32 stride, const void *ptr)
{
    ATTR;
    u32 *p;
    if (i >= 16) return;
    attr[i].size = size; attr[i].type = type; attr[i].norm = norm; attr[i].stride = stride;
    attr[i].buffer = array_buf; attr[i].ptr = (const u8 *)ptr;
    if (!array_buf) return;                       /* client array: sent with the draw */
    gb_lock();
    p = gb_put(GB_ATTRIB_OFFSET, 6);
    p[0] = i; p[1] = size; p[2] = type; p[3] = norm; p[4] = stride; p[5] = (u32)ptr;
    gb_unlock();
}

static int client_arrays(void)
{
    ATTR;
    u32 i;
    for (i = 0; i < 16; i++)
        if (attr[i].on && !attr[i].buffer && attr[i].ptr) return 1;
    return 0;
}

/* copy vertices 0 .. last of every enabled client-side array */
static void send_client_arrays(u32 last)
{
    ATTR;
    u32 i, *p;
    for (i = 0; i < 16; i++) {
        attrib_t *a = &attr[i];
        u32 elem, stride, bytes;
        if (!a->on || a->buffer || !a->ptr) continue;
        elem = a->size * type_bytes(a->type);
        stride = a->stride ? a->stride : elem;
        bytes = last * stride + elem;
        gb_lock();
        p = gb_put(GB_ATTRIB_DATA, 6 + GB_PAD(bytes));
        p[0] = i; p[1] = a->size; p[2] = a->type; p[3] = a->norm; p[4] = a->stride; p[5] = bytes;
        gb_bytes(p + 6, a->ptr, bytes);
        gb_unlock();
    }
}

static u32 max_index(const u8 *idx, u32 count, u32 type)
{
    u32 i, m = 0, v;
    for (i = 0; i < count; i++) {
        v = type == 0x1401 ? idx[i] : type == 0x1403 ? ((const u16 *)idx)[i] : ((const u32 *)idx)[i];
        if (v > m) m = v;
    }
    return m;
}

void glDrawArrays(u32 mode, s32 first, s32 count)
{
    u32 *p;
    if (count <= 0) return;
    if (client_arrays()) send_client_arrays(first + count - 1);
    gb_lock();
    p = gb_put(GB_DRAW_ARRAYS, 3);
    p[0] = mode; p[1] = first; p[2] = count;
    gb_unlock();
}

void glDrawElements(u32 mode, s32 count, u32 type, const void *indices)
{
    u32 size = type_bytes(type), bytes = count * size, *p;
    if (count <= 0) return;
    if (client_arrays()) {
        u32 last = 0xffff;
        if (element_buf) {
            shadow_t *s = shadow(element_buf, 0);
            if (s && s->data && (u32)indices + bytes <= s->size) last = max_index(s->data + (u32)indices, count, type);
        } else {
            last = max_index((const u8 *)indices, count, type);
        }
        send_client_arrays(last);
    }
    gb_lock();
    if (element_buf) {
        p = gb_put(GB_DRAW_ELEMENTS, 4);
        p[0] = mode; p[1] = count; p[2] = type; p[3] = (u32)indices;
    } else {
        p = gb_put(GB_DRAW_INDEXED, 4 + GB_PAD(bytes));
        p[0] = mode; p[1] = count; p[2] = type; p[3] = bytes;
        gb_bytes(p + 4, indices, bytes);
    }
    gb_unlock();
}

/* ---- queries (round trip) ---- */
static u32 ask_name(u32 op, u32 prog, const char *name)
{
    u32 n = strlen(name), *p, r = (u32)-1;
    const u32 *rep;
    gb_lock();
    p = gb_put(op, 2 + GB_PAD(n));
    p[0] = prog; p[1] = n;
    gb_bytes(p + 2, name, n);
    if (gb_call(&rep) >= 4) r = rep[0];
    gb_unlock();
    return r;
}
s32 glGetUniformLocation(u32 prog, const char *name) { return (s32)ask_name(GB_UNIFORM_LOC, prog, name); }
s32 glGetAttribLocation(u32 prog, const char *name) { return (s32)ask_name(GB_ATTRIB_LOC, prog, name); }

static u32 ask2(u32 op, u32 a, u32 b, u32 fallback)
{
    u32 *p, r = fallback;
    const u32 *rep;
    gb_lock();
    p = gb_put(op, 2);
    p[0] = a; p[1] = b;
    if (gb_call(&rep) >= 4) r = rep[0];
    gb_unlock();
    return r;
}
void glGetShaderiv(u32 s, u32 pn, s32 *out) { *out = (s32)ask2(GB_SHADER_IV, s, pn, pn == 0x8B81); }
void glGetProgramiv(u32 p, u32 pn, s32 *out) { *out = (s32)ask2(GB_PROGRAM_IV, p, pn, pn == 0x8B82); }
u32 glCheckFramebufferStatus(u32 target) { return ask2(GB_FB_STATUS, target, 0, 0x8CD5); }

static void copy_text(char *dst, s32 max, const void *src, u32 n, s32 *len)
{
    if (max <= 0) { if (len) *len = 0; return; }
    if ((s32)n > max - 1) n = max - 1;
    memcpy(dst, src, n); dst[n] = 0;
    if (len) *len = n;
}
static void info_log(u32 op, u32 obj, s32 max, s32 *len, char *out)
{
    u32 *p, n;
    const u32 *rep;
    gb_lock();
    p = gb_put(op, 1);
    p[0] = obj;
    n = gb_call(&rep);
    copy_text(out, max, rep, n, len);
    gb_unlock();
}
void glGetShaderInfoLog(u32 s, s32 max, s32 *len, char *log) { info_log(GB_SHADER_LOG, s, max, len, log); }
void glGetProgramInfoLog(u32 p, s32 max, s32 *len, char *log) { info_log(GB_PROGRAM_LOG, p, max, len, log); }

static void active(u32 uniform_, u32 prog, u32 index, s32 max, s32 *len, s32 *size, u32 *type, char *name)
{
    u32 *p, n;
    const u32 *rep;
    gb_lock();
    p = gb_put(GB_ACTIVE, 3);
    p[0] = uniform_; p[1] = prog; p[2] = index;
    n = gb_call(&rep);
    if (n >= 8) {
        if (size) *size = rep[0];
        if (type) *type = rep[1];
        copy_text(name, max, rep + 2, n - 8, len);
    } else {
        if (size) *size = 1;
        if (type) *type = 0x1406;
        copy_text(name, max, "", 0, len);
    }
    gb_unlock();
}
void glGetActiveAttrib(u32 p, u32 i, s32 max, s32 *len, s32 *size, u32 *type, char *name) { active(0, p, i, max, len, size, type, name); }
void glGetActiveUniform(u32 p, u32 i, s32 max, s32 *len, s32 *size, u32 *type, char *name) { active(1, p, i, max, len, size, type, name); }
void glGetAttachedShaders(u32 prog, s32 max, s32 *count, u32 *shaders)
{
    u32 *p, n, i, c = 0;
    const u32 *rep;
    gb_lock();
    p = gb_put(GB_ATTACHED, 2);
    p[0] = prog; p[1] = max;
    n = gb_call(&rep);
    if (n >= 4) {
        c = rep[0];
        if ((s32)c > max) c = max;
        for (i = 0; i < c && 4 + 4 * i < n - 0; i++) shaders[i] = rep[1 + i];
    }
    if (count) *count = c;
    gb_unlock();
}

/* glGet: values this library knows itself are not asked */
static int known(u32 pname, s32 *v)
{
    switch (pname) {
    case 0x0CF5: *v = unpack_align; return 1;
    case 0x0D05: *v = pack_align; return 1;
    case 0x8CA6: *v = cur_fbo; return 1;            /* FRAMEBUFFER_BINDING */
    case 0x8CA7: *v = cur_rbo; return 1;            /* RENDERBUFFER_BINDING */
    case 0x8B8D: *v = cur_prog; return 1;           /* CURRENT_PROGRAM */
    case 0x8894: *v = array_buf; return 1;          /* ARRAY_BUFFER_BINDING */
    case 0x8895: *v = element_buf; return 1;        /* ELEMENT_ARRAY_BUFFER_BINDING */
    case 0x8069: *v = tex2d[unit]; return 1;        /* TEXTURE_BINDING_2D */
    case 0x84E0: *v = 0x84C0 + unit; return 1;      /* ACTIVE_TEXTURE */
    case 0x8DF9: *v = 0; return 1;                  /* NUM_SHADER_BINARY_FORMATS */
    case 0x86A2: *v = 0; return 1;                  /* NUM_COMPRESSED_TEXTURE_FORMATS */
    case 0x8DFA: *v = 1; return 1;                  /* SHADER_COMPILER */
    case 0x8DFB: case 0x8DFD: *v = 256; return 1;   /* MAX_VERTEX / FRAGMENT_UNIFORM_VECTORS */
    case 0x8DFC: *v = 8; return 1;                  /* MAX_VARYING_VECTORS */
    case 0x8B9A: *v = 0x1401; return 1;             /* IMPLEMENTATION_COLOR_READ_TYPE */
    case 0x8B9B: *v = 0x1908; return 1;             /* IMPLEMENTATION_COLOR_READ_FORMAT */
    }
    return 0;
}
static u32 values_of(u32 pname)
{
    switch (pname) {
    case 0x0BA2: case 0x0C10: case 0x0C22: case 0x0C23: case 0x8005: return 4;  /* viewport, scissor, colors, mask */
    case 0x846D: case 0x846E: case 0x0B70: case 0x0D3A: return 2;              /* ranges, max viewport dims */
    }
    return 1;
}
/* int -> IEEE single, without the compiler's helper (the firmware libc has no __aeabi_i2f) */
static u32 int_to_float(s32 v)
{
    u32 sign = 0, m, e = 0;
    if (!v) return 0;
    if (v < 0) { sign = 0x80000000u; m = (u32)-v; } else m = (u32)v;
    while (m >> (e + 1)) e++;                       /* e = index of the highest set bit */
    m = e > 23 ? m >> (e - 23) : m << (23 - e);     /* GL values are small: truncation is fine */
    return sign | ((127 + e) << 23) | (m & 0x7fffff);
}
static void get(u32 pname, u32 kind, void *out)
{
    s32 v; u32 i, n, count, *p;
    const u32 *rep;
    if (known(pname, &v)) {
        if (kind == 1) *(u32 *)out = int_to_float(v);
        else if (kind == 2) *(u8 *)out = v != 0;
        else *(s32 *)out = v;
        return;
    }
    count = values_of(pname);
    gb_lock();
    p = gb_put(GB_GET, 2);
    p[0] = pname; p[1] = kind;
    n = gb_call(&rep);
    for (i = 0; i < count && 4 * i < n; i++) {
        if (kind == 2) ((u8 *)out)[i] = rep[i] != 0;
        else ((u32 *)out)[i] = rep[i];
    }
    gb_unlock();
}
void glGetIntegerv(u32 pn, s32 *o) { get(pn, 0, o); }
void glGetFloatv(u32 pn, void *o) { get(pn, 1, o); }
void glGetBooleanv(u32 pn, void *o) { get(pn, 2, o); }
u8 glIsEnabled(u32 cap) { u8 b = 0; get(cap, 2, &b); return b; }
u32 glGetError(void) { return 0; }

/* Identify as the unit's GPU driver; applications choose code paths by these strings. */
const u8 *glGetString(u32 name)
{
    switch (name) {
    case 0x1F00: return (const u8 *)"Imagination Technologies";
    case 0x1F01: return (const u8 *)"PowerVR SGX 544MP";
    case 0x1F02: return (const u8 *)"OpenGL ES 2.0 build 1.10@2359963";
    case 0x8B8C: return (const u8 *)"OpenGL ES GLSL ES 1.00";
    case 0x1F03: return (const u8 *)"GL_OES_texture_npot GL_OES_depth24 GL_OES_rgb8_rgba8 GL_OES_standard_derivatives "
                                    "GL_OES_vertex_half_float GL_OES_element_index_uint GL_OES_packed_depth_stencil "
                                    "GL_IMG_texture_format_BGRA8888 GL_EXT_texture_format_BGRA8888 GL_EXT_blend_minmax";
    }
    return (const u8 *)"";
}

void glReadPixels(s32 x, s32 y, s32 w, s32 h, u32 fmt, u32 type, void *pixels)
{
    u32 bpp = pixel_bytes(fmt, type), tight = w * bpp, stride = row_bytes(w, bpp, pack_align), n, i, *p;
    const u32 *rep;
    if (w <= 0 || h <= 0) return;
    gb_lock();
    p = gb_put(GB_READ_PIXELS, 7);
    p[0] = x; p[1] = y; p[2] = w; p[3] = h; p[4] = fmt; p[5] = type; p[6] = tight;
    n = gb_call(&rep);
    if (n >= tight * h)
        for (i = 0; i < (u32)h; i++) memcpy((u8 *)pixels + i * stride, (const u8 *)rep + i * tight, tight);
    else
        memset(pixels, 0, stride * h);
    gb_unlock();
}

/* rarely used queries: answered locally */
u8 glIsTexture(u32 n) { return n != 0; }
u8 glIsBuffer(u32 n) { return n != 0; }
u8 glIsFramebuffer(u32 n) { return n != 0; }
u8 glIsRenderbuffer(u32 n) { return n != 0; }
u8 glIsShader(u32 n) { return n != 0; }
u8 glIsProgram(u32 n) { return n != 0; }
void glGetTexParameteriv(u32 t, u32 pn, s32 *v) { *v = 0; }
void glGetTexParameterfv(u32 t, u32 pn, u32 *v) { *v = 0; }
void glGetRenderbufferParameteriv(u32 t, u32 pn, s32 *v) { *v = 0; }
void glGetFramebufferAttachmentParameteriv(u32 t, u32 a, u32 pn, s32 *v) { *v = 0; }
void glGetUniformfv(u32 p, s32 l, u32 *v) { *v = 0; }
void glGetUniformiv(u32 p, s32 l, s32 *v) { *v = 0; }
void glGetShaderSource(u32 s, s32 max, s32 *len, char *src) { copy_text(src, max, "", 0, len); }
void glGetBufferParameteriv(u32 t, u32 pn, s32 *v)
{
    shadow_t *s = t == 0x8893 ? shadow(element_buf, 0) : NULL;
    *v = 0;
    if (pn == 0x8764 && s) *v = s->size;            /* BUFFER_SIZE */
    else if (pn == 0x8765) *v = 0x88E4;             /* BUFFER_USAGE: STATIC_DRAW */
}
void glGetVertexAttribiv(u32 i, u32 pn, s32 *v)
{
    ATTR;
    *v = 0;
    if (i >= 16) return;
    switch (pn) {
    case 0x8622: *v = attr[i].on; break;
    case 0x8623: *v = attr[i].size; break;
    case 0x8624: *v = attr[i].stride; break;
    case 0x8625: *v = attr[i].type; break;
    case 0x886A: *v = attr[i].norm; break;
    case 0x889F: *v = attr[i].buffer; break;
    }
}
void glGetVertexAttribPointerv(u32 i, u32 pn, const void **v) { ATTR; *v = i < 16 ? attr[i].ptr : NULL; }
void glGetShaderPrecisionFormat(u32 shader, u32 prec, s32 *range, s32 *precision)
{
    if (prec >= 0x8DF3) { range[0] = 31; range[1] = 30; *precision = 0; }   /* int types */
    else { range[0] = 127; range[1] = 127; *precision = 23; }
}
void glEGLImageTargetTexture2DOES(u32 target, void *image) { gb_logv("glEGLImageTargetTexture2DOES: not supported", target, (u32)image, 0); }

/* for eglGetProcAddress */
#define GB_ENTRY(f, n) {#f, (void *)f},
const struct gl_entry { const char *name; void *fn; } gb_gl_entries[] = {
    GB_PLAIN_CALLS(GB_ENTRY)
#define E(f) {#f, (void *)f},
    E(glGenTextures) E(glGenBuffers) E(glGenFramebuffers) E(glGenRenderbuffers) E(glDeleteTextures)
    E(glDeleteBuffers) E(glDeleteFramebuffers) E(glDeleteRenderbuffers) E(glCreateShader) E(glCreateProgram)
    E(glDeleteShader) E(glDeleteProgram) E(glFinish) E(glFlush) E(glBufferData) E(glBufferSubData)
    E(glTexImage2D) E(glTexSubImage2D) E(glTexParameteriv) E(glTexParameterfv) E(glCompressedTexImage2D)
    E(glCompressedTexSubImage2D) E(glShaderSource) E(glShaderBinary) E(glReleaseShaderCompiler)
    E(glValidateProgram) E(glBindAttribLocation) E(glUniform1f) E(glUniform2f) E(glUniform3f) E(glUniform4f)
    E(glUniform1i) E(glUniform2i) E(glUniform3i) E(glUniform4i) E(glUniform1fv) E(glUniform2fv) E(glUniform3fv)
    E(glUniform4fv) E(glUniform1iv) E(glUniform2iv) E(glUniform3iv) E(glUniform4iv) E(glUniformMatrix2fv)
    E(glUniformMatrix3fv) E(glUniformMatrix4fv) E(glVertexAttrib1f) E(glVertexAttrib2f) E(glVertexAttrib3f)
    E(glVertexAttrib1fv) E(glVertexAttrib2fv) E(glVertexAttrib3fv) E(glVertexAttrib4fv) E(glVertexAttribPointer)
    E(glDrawArrays) E(glDrawElements) E(glGetUniformLocation) E(glGetAttribLocation) E(glGetShaderiv)
    E(glGetProgramiv) E(glCheckFramebufferStatus) E(glGetShaderInfoLog) E(glGetProgramInfoLog)
    E(glGetActiveAttrib) E(glGetActiveUniform) E(glGetAttachedShaders) E(glGetIntegerv) E(glGetFloatv)
    E(glGetBooleanv) E(glIsEnabled) E(glGetError) E(glGetString) E(glReadPixels) E(glIsTexture) E(glIsBuffer)
    E(glIsFramebuffer) E(glIsRenderbuffer) E(glIsShader) E(glIsProgram) E(glGetTexParameteriv)
    E(glGetTexParameterfv) E(glGetRenderbufferParameteriv) E(glGetFramebufferAttachmentParameteriv)
    E(glGetUniformfv) E(glGetUniformiv) E(glGetShaderSource) E(glGetBufferParameteriv) E(glGetVertexAttribiv)
    E(glGetVertexAttribPointerv) E(glGetShaderPrecisionFormat) E(glEGLImageTargetTexture2DOES)
#undef E
    {0, 0}
};
