/* SPDX-License-Identifier: GPL-2.0-or-later */
/* synemu3: guest-side QNX Screen object model shared by screen.c and egl.c.
 * Property IDs are from QNX SDP 6.6 screen.h (SCREEN_PROPERTY_*). */
#ifndef SCR_H
#define SCR_H
#include "gb.h"

/* The panel's size. tools/build_ifs.py finds the marker in libscreen.so.1 and writes the size of the screen type chosen on
 * the Features page behind it (features.py SCREENS); as compiled it is the 8" unit's. */
extern const volatile u32 synemu_panel[4];
#define DISP_W (synemu_panel[2])
#define DISP_H (synemu_panel[3])

enum { K_CTX = 1, K_WIN, K_BUF, K_PIX, K_EVT, K_DISP, K_GRP, K_DEV };

#define P_ALPHA_MODE 1
#define P_BUFFER_COUNT 4
#define P_BUFFER_SIZE 5
#define P_CLASS 7
#define P_DISPLAY 11
#define P_FORMAT 14
#define P_GLOBAL_ALPHA 16
#define P_GROUP 18
#define P_ID_STRING 20
#define P_NAME 30
#define P_OWNER_PID 31
#define P_PHYS_CONTIG 32
#define P_POINTER 34
#define P_POSITION 35
#define P_RENDER_BUFFERS 37
#define P_ROTATION 38
#define P_SIZE 40
#define P_SOURCE_POSITION 41
#define P_SOURCE_SIZE 42
#define P_STRIDE 44
#define P_SWAP_INTERVAL 45
#define P_TRANSPARENCY 46
#define P_TYPE 47
#define P_USAGE 48
#define P_USER_DATA 49
#define P_USER_HANDLE 50
#define P_VISIBLE 51
#define P_WINDOW 52
#define P_RENDER_BUFFER_COUNT 53
#define P_ZORDER 54
#define P_PHYSICAL_ADDRESS 55
#define P_DISPLAY_COUNT 59
#define P_DISPLAYS 60
#define P_ATTACHED 64
#define P_DETACHABLE 65
#define P_NATIVE_RESOLUTION 66
#define P_PHYSICAL_SIZE 69
#define P_FORMAT_COUNT 70
#define P_FORMATS 71
#define P_TIMESTAMP 78
#define P_IDLE_STATE 81
#define P_KEEP_AWAKES 82
#define P_ID 87
#define P_POWER_MODE 88
#define P_MODE_COUNT 89
#define P_MODE 90
#define P_CONTEXT 95
#define P_OBJECT_TYPE 100
#define P_DPI 115

#define P_PLANAR_OFFSETS 33
#define P_NATIVE_IMAGE 113
#define FMT_RGBA8888 8
#define FMT_NV12 12             /* screen.h: 10 = YVU9, 11 = YUV420, 12 = NV12 */
#define NPROP 140
#define NBUF 32                 /* video windows ask for many (screen_writer: decoder refs + display = 26) */

typedef struct sobj {
    u32 kind;
    s32 iv[NPROP][4];           /* integer properties */
    u8 set[NPROP];
    void *pv[NPROP];            /* pointer properties */
    char name[64];              /* group name / ID string */
    struct sobj *bufs[NBUF];    /* window/pixmap render buffers */
    u32 nbuf, front;
    void *mem;                  /* buffer memory */
    struct sobj *owner;
    u32 posted;                 /* raster window has been posted to the host */
    u32 contig;                 /* buffer: physically contiguous (camera capture writes it), sum: last refresh sample */
    u32 sum;
    s32 slot;                   /* 1 + index in the shared window table (0 = none) */
    u32 rid;                    /* id of this window's picture on the host (GB_RASTER), 0 = none yet */
    s32 remote;                 /* proxy for another process's window: 1 + table index */
    u32 gl;                     /* an EGL surface was made for this window */
    char grp[64];               /* window group this window joined (screen_join_window_group) */
} sobj_t;

sobj_t *scr_display(void);
void scr_win_size(sobj_t *w, u32 *pw, u32 *ph);
void scr_win_geom(sobj_t *w, s32 *g);   /* x, y, zorder, visible, global alpha (window manager's view) */
#endif
