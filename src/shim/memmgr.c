/* SPDX-License-Identifier: GPL-2.0-or-later */
/* synemu3: libmemmgr.so.1 replacement (OMAP TILER memory manager). The VM has no TILER, so all
 * buffers are plain memory. TilerMem_VirtToPhys reports addresses in the 0x78000000-0x7fffffff
 * window, which the IVA-HD decoder plugin treats as non-tiled ("page mode") memory. */
typedef unsigned int u32;

u32 TilerMem_VirtToPhys(void *v) { return v ? 0x78000000u | ((u32)v & 0x07ffffffu) : 0; }
u32 TilerMgr_VirtToPhys(void *v) { return TilerMem_VirtToPhys(v); }
u32 TilerMem_GetStride(u32 phys) { return 0; }
int MemMgr_PageSize(void) { return 4096; }
void *MemMgr_Alloc(void *blocks, int n) { return 0; }
int MemMgr_Free(void *p) { return -1; }
void *MemMgr_Map(void *blocks, int n) { return 0; }
int MemMgr_UnMap(void *p) { return -1; }
int MemMgr_Is1DBlock(void *p) { return 0; }
int MemMgr_Is2DBlock(void *p) { return 0; }
int MemMgr_IsMapped(void *p) { return 0; }
u32 MemMgr_GetStride(void *p) { return 0; }
int TilerMgr_Open(void) { return 0; }
int TilerMgr_Close(void) { return 0; }
u32 TilerMgr_Alloc(int fmt, u32 w, u32 h) { return 0; }
int TilerMgr_Free(u32 a) { return -1; }
u32 TilerMgr_PageModeAlloc(u32 len) { return 0; }
int TilerMgr_PageModeFree(u32 a) { return -1; }
u32 TilerMgr_Map(void *p, u32 len) { return 0; }
int TilerMgr_Unmap(u32 a) { return -1; }
