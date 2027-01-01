/* SPDX-License-Identifier: GPL-2.0-or-later
 *
 * synemu3 GL bridge protocol, shared by the guest libraries (src/shim) and the host renderer (src/glhost).
 *
 * Transport: the guest writes a batch into a shared memory window and its length into a register of the emulated
 * board (qemu: omap5-uevm "GL bridge"); QEMU forwards [u32 length][batch] over a stream socket to glhost and puts
 * the reply ([u32 length][bytes]) into the second half of the window.
 *
 * A batch is a sequence of records. Each record starts with one header word:
 *     bits 0..9  = opcode (GB_*), bits 10..31 = number of 32-bit payload words that follow.
 * The first record of every batch is GB_CLIENT(pid): the host keeps GL objects and a context per guest process.
 * Guest-side object names (textures, buffers, ...) are allocated by the guest, per process and per kind; the host
 * maps them to its own names. Only records that need an answer end a batch with a reply (one per batch).
 */
#ifndef GBPROTO_H
#define GBPROTO_H

#define GB_HDR(op, words)   ((unsigned)(op) | ((unsigned)(words) << 10))
#define GB_OP(h)            ((h) & 0x3ff)
#define GB_WORDS(h)         ((h) >> 10)

/* Object kinds (guest name spaces) */
enum { GB_K_TEXTURE, GB_K_BUFFER, GB_K_FRAMEBUFFER, GB_K_RENDERBUFFER, GB_K_PROGRAM, GB_K_COUNT };

/* GL calls with only scalar arguments. X(name, arity) */
#define GB_PLAIN_CALLS(X) \
    X(glActiveTexture, 1) X(glBlendColor, 4) X(glBlendEquation, 1) X(glBlendEquationSeparate, 2) \
    X(glBlendFunc, 2) X(glBlendFuncSeparate, 4) X(glClear, 1) X(glClearColor, 4) X(glClearDepthf, 1) \
    X(glClearStencil, 1) X(glColorMask, 4) X(glCullFace, 1) X(glDepthFunc, 1) X(glDepthMask, 1) \
    X(glDepthRangef, 2) X(glDisable, 1) X(glEnable, 1) X(glFrontFace, 1) X(glHint, 2) X(glLineWidth, 1) \
    X(glPolygonOffset, 2) X(glSampleCoverage, 2) X(glScissor, 4) X(glViewport, 4) X(glStencilFunc, 3) \
    X(glStencilFuncSeparate, 4) X(glStencilMask, 1) X(glStencilMaskSeparate, 2) X(glStencilOp, 3) \
    X(glStencilOpSeparate, 4) X(glVertexAttrib4f, 5) X(glTexParameteri, 3) X(glTexParameterf, 3) \
    X(glCopyTexImage2D, 8) X(glCopyTexSubImage2D, 8) X(glGenerateMipmap, 1) X(glBindBuffer, 2) \
    X(glBindFramebuffer, 2) X(glBindRenderbuffer, 2) X(glBindTexture, 2) X(glUseProgram, 1) \
    X(glAttachShader, 2) X(glDetachShader, 2) X(glCompileShader, 1) X(glLinkProgram, 1) \
    X(glFramebufferRenderbuffer, 4) X(glFramebufferTexture2D, 5) X(glRenderbufferStorage, 4) \
    X(glEnableVertexAttribArray, 1) X(glDisableVertexAttribArray, 1) X(glPixelStorei, 2)

enum {
    GB_NONE = 0,
    /* bridge / system */
    GB_CLIENT,          /* pid [context]: a program with separate EGL contexts (gb_contexts) also gives the context's number */
    GB_LOG,             /* len, a, b, c, text */
    GB_INPUT,           /* -> n x {type, code, value, unit} */
    GB_GPS,             /* -> valid, lat*1e7, lon*1e7, utc seconds, milliseconds */
    GB_RASTER,          /* CPU-drawn window: id x y dw dh w h stride format z visible alpha nbytes, pixels */
    GB_VDEC,            /* video decode, see src/glhost/vdec.h */
    GB_SWAP,            /* w h window x y z visible alpha display_w display_h (w = 0: surface gone) -> 0 */
    /* GL with data or replies */
    GB_GEN,             /* kind, n, names... */
    GB_DELETE,          /* kind, n, names... */
    GB_CREATE_SHADER,   /* name, type */
    GB_CREATE_PROGRAM,  /* name */
    GB_DELETE_OBJECT,   /* name (shader or program) */
    GB_BUFFER_DATA,     /* target, size, usage */
    GB_BUFFER_SUB,      /* target, offset, size, bytes */
    GB_TEX_IMAGE,       /* target level ifmt w h fmt type nbytes, bytes (rows tightly packed; nbytes 0 = no data) */
    GB_TEX_SUB,         /* target level x y w h fmt type nbytes, bytes */
    GB_SHADER_SOURCE,   /* shader, nbytes, text */
    GB_BIND_ATTRIB,     /* program, index, nbytes, name */
    GB_UNIFORM,         /* location, count, components, is_int, values */
    GB_UNIFORM_MATRIX,  /* location, count, dim, transpose, values */
    GB_ATTRIB_OFFSET,   /* index size type normalized stride offset (array buffer bound) */
    GB_ATTRIB_DATA,     /* index size type normalized stride nbytes, bytes (client-side array) */
    GB_DRAW_ARRAYS,     /* mode first count */
    GB_DRAW_ELEMENTS,   /* mode count type offset (element buffer bound) */
    GB_DRAW_INDEXED,    /* mode count type nbytes, indices (client-side indices) */
    GB_UNIFORM_LOC,     /* program, nbytes, name -> location */
    GB_ATTRIB_LOC,      /* program, nbytes, name -> location */
    GB_SHADER_IV,       /* shader, pname -> value */
    GB_PROGRAM_IV,      /* program, pname -> value */
    GB_SHADER_LOG,      /* shader -> text */
    GB_PROGRAM_LOG,     /* program -> text */
    GB_ACTIVE,          /* uniform?, program, index -> size, type, name */
    GB_GET,             /* pname, kind (0 int, 1 float, 2 bool) -> 16 values */
    GB_READ_PIXELS,     /* x y w h fmt type row_bytes -> rows */
    GB_FB_STATUS,       /* target -> status */
    GB_ATTACHED,        /* program, max -> n, shader names */
    GB_WINSTATE,        /* pid z visible [window x y alpha]: the window manager changed another process's GL window (no redraw needed) */
    GB_CLIENTS,         /* -> pid of every process the host keeps a context for */
    GB_GONE,            /* pid [context]: that process has ended, free its objects, contexts and windows; or only that context */
    GB_WINDOWS,         /* this process has several GL windows from now on: keep a picture for each */
    GB_PLAIN_BASE = 64  /* GB_PLAIN_BASE + index in GB_PLAIN_CALLS */
};

#define GB_PLAIN_ENUM(name, n) GB_P_##name,
enum { GB_PLAIN_CALLS(GB_PLAIN_ENUM) GB_P_COUNT };
#undef GB_PLAIN_ENUM

/* GB_INPUT event types */
/* Same order as QNX Screen's SCREEN_EVENT_MTOUCH_TOUCH / MOVE / RELEASE (100..102); the guest adds -100. */
enum { GB_EV_TOUCH_DOWN = 200, GB_EV_TOUCH_MOVE = 201, GB_EV_TOUCH_UP = 202 };

#define GB_WINDOW       0x01000000u        /* shared memory window: 16 MiB at guest physical 0x7e000000 */
#define GB_HALF         (GB_WINDOW / 2)     /* request half | reply half */
#define GB_MAX_PAYLOAD  (6u << 20)          /* largest single record payload a library builds */
#endif
