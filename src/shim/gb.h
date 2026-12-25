/* SPDX-License-Identifier: GPL-2.0-or-later
 * Guest side of the synemu3 GL bridge: freestanding declarations (the libraries link only against the firmware's
 * libc.so.3) and the bridge API used by gl.c, egl.c, screen.c, dce.c and agnss.c. */
#ifndef GB_H
#define GB_H
typedef unsigned int u32; typedef int s32; typedef unsigned short u16; typedef unsigned char u8;
typedef unsigned long long u64;
#define NULL ((void *)0)

extern void *malloc(unsigned long); extern void *calloc(unsigned long, unsigned long);
extern void *realloc(void *, unsigned long); extern void free(void *);
extern void *memcpy(void *, const void *, unsigned long); extern void *memset(void *, int, unsigned long);
extern void *memmove(void *, const void *, unsigned long);
extern int memcmp(const void *, const void *, unsigned long);
extern unsigned long strlen(const char *); extern int strcmp(const char *, const char *);
extern int strncmp(const char *, const char *, unsigned long);
extern int open(const char *, int, ...); extern long write(int, const void *, unsigned long); extern int close(int);
extern int usleep(unsigned); extern int sched_yield(void); extern int getpid(void); extern int kill(int, int);
extern int *__get_errno_ptr(void);
extern void *mmap_device_memory(void *, unsigned long, int, int, unsigned long long);

#include "gbproto.h"

/* Calls are queued per process and sent in batches. Hold the lock around building a record and, for calls with an
 * answer, until the reply has been read (gb_call keeps the bridge reserved for this process until gb_unlock). */
void gb_lock(void);
void gb_unlock(void);
u32 *gb_put(u32 op, u32 words);        /* append a record, returns its payload (words * 4 bytes) */
void gb_flush(void);                   /* send what is queued */
u32 gb_call(const u32 **reply);        /* send and wait; returns the reply length in bytes */
void gb_reap(void);                    /* tell the host which processes have ended; call with the lock held */
void gb_log(const char *text);
void gb_logv(const char *text, u32 a, u32 b, u32 c);
/* copy n bytes to a payload and zero the padding up to the next word */
void gb_bytes(u32 *dst, const void *src, u32 n);
#define GB_PAD(n) (((n) + 3) / 4)
#endif
