/* SPDX-License-Identifier: GPL-2.0-or-later */
/* synemu3: vdec backend stub for platforms without one yet (Linux, Windows).
 * Windows: replace with a Media Foundation H.264 MFT backend (vdec_mf.c) implementing vdec.h. */
#include <stddef.h>
#include "vdec.h"
const char *vdec_backend_name(void) { return "none"; }
vdec_backend *vdec_backend_open(void) { return NULL; }
int vdec_backend_decode(vdec_backend *b, const uint8_t *au, size_t n, int64_t tag, vdec_frame_cb cb, void *user) { (void)b; (void)au; (void)n; (void)tag; (void)cb; (void)user; return -1; }
void vdec_backend_close(vdec_backend *b) { (void)b; }
