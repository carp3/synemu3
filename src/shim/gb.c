/* SPDX-License-Identifier: GPL-2.0-or-later
 * GL bridge transport (guest). See gbproto.h for the protocol.
 *
 * The shared window and its registers are the same physical memory for every guest process, so a batch is built
 * in a private queue and copied into the window under a lock that lives in the window itself (the last words of
 * the request half). A caller that expects a reply keeps that lock until gb_unlock(), so no other process can
 * overwrite the reply half before it has been read. */
#include "gb.h"

#define REGS_PHYS   0x7ff00000ULL
#define WIN_PHYS    0x7e000000ULL
#define REG_SEND    0                  /* write: batch length in bytes (the call returns when the reply is there) */
#define REG_REPLY   2                  /* read: reply length in bytes */
#define QUEUE_WORDS ((GB_HALF - 64) / 4 - 2)

static volatile u32 *regs;
static u32 *win, *queue, qlen;         /* qlen in words */
static volatile int *xlock, *xowner;   /* cross-process lock in the window */
static volatile int local_lock;        /* threads of this process */
static int ready, offline, reserved;

static void reap(void);

static void setup(void)
{
    void *r, *w;
    if (ready)
        return;
    ready = 1;
    /* QNX protection bits: PROT_READ 0x100, PROT_WRITE 0x200, PROT_NOCACHE 0x800 */
    r = mmap_device_memory(0, 0x1000, 0xb00, 0, REGS_PHYS);
    w = mmap_device_memory(0, GB_WINDOW, 0x300, 0, WIN_PHYS);
    queue = (u32 *)malloc(QUEUE_WORDS * 4);
    if (r == (void *)-1 || w == (void *)-1 || !queue) {
        offline = 1;                   /* no bridge (not running in the emulator): calls are dropped */
        return;
    }
    regs = (volatile u32 *)r;
    win = (u32 *)w;
    xlock = (volatile int *)((u8 *)w + GB_HALF - 16);
    xowner = xlock + 1;
    reap();                            /* before the first GL call, so that this process gets a place */
}

static void xacquire(void)
{
    int me = getpid(), spins = 0;
    while (__atomic_exchange_n(xlock, 1, __ATOMIC_ACQUIRE)) {
        if (++spins < 8)
            sched_yield();
        else
            usleep(200);
        if ((spins & 2047) == 0) {     /* a process that died holding the lock frees it */
            int o = *xowner;
            if (o && o != me && kill(o, 0) != 0)
                break;
        }
    }
    *xowner = me;
}

static void xrelease(void)
{
    *xowner = 0;
    __atomic_store_n(xlock, 0, __ATOMIC_RELEASE);
}

/* The host cannot see a process end, and it has room for a limited number. So each new process, and now and then one that
 * draws, asks for the list and reports those that no longer exist. */
static void reap(void)
{
    u32 pids[32], n, i;
    if (offline)
        return;
    xacquire();
    win[0] = GB_HDR(GB_CLIENT, 1); win[1] = (u32)getpid(); win[2] = GB_HDR(GB_CLIENTS, 0);
    regs[REG_SEND] = 12;
    n = regs[REG_REPLY] / 4;           /* a host without GB_CLIENTS answers nothing */
    if (n > 32) n = 32;
    memcpy(pids, win + GB_HALF / 4, n * 4);
    for (i = 0; i < n; i++)
        if ((int)pids[i] > 0 && kill((int)pids[i], 0) != 0 && *__get_errno_ptr() == 3 /* ESRCH */) {
            win[2] = GB_HDR(GB_GONE, 1); win[3] = pids[i];
            regs[REG_SEND] = 16;
        }
    xrelease();
}
void gb_reap(void) { if (!reserved) reap(); }

void gb_lock(void)
{
    int spins = 0;
    setup();
    while (__atomic_exchange_n(&local_lock, 1, __ATOMIC_ACQUIRE))
        if (++spins < 8) sched_yield(); else usleep(300);
}

void gb_unlock(void)
{
    if (reserved) {
        reserved = 0;
        xrelease();
    }
    __atomic_store_n(&local_lock, 0, __ATOMIC_RELEASE);
}

static void send_queue(void)
{
    u32 bytes;
    if (!qlen)
        return;
    if (offline) {
        qlen = 0;
        return;
    }
    if (!reserved)
        xacquire();
    win[0] = GB_HDR(GB_CLIENT, 1);
    win[1] = (u32)getpid();
    memcpy(win + 2, queue, qlen * 4);
    bytes = (qlen + 2) * 4;
    qlen = 0;
    regs[REG_SEND] = bytes;
    if (!reserved)
        xrelease();
}

u32 *gb_put(u32 op, u32 words)
{
    u32 *p;
    if (qlen + 1 + words > QUEUE_WORDS)
        send_queue();
    if (offline && 1 + words > QUEUE_WORDS)
        words = 0;
    p = queue + qlen;
    p[0] = GB_HDR(op, words);
    qlen += 1 + words;
    return p + 1;
}

void gb_flush(void)
{
    send_queue();
}

u32 gb_call(const u32 **reply)
{
    static const u32 none[4];
    if (offline) {
        qlen = 0;
        *reply = none;
        return 0;
    }
    if (!reserved) {
        xacquire();
        reserved = 1;                  /* released by gb_unlock */
    }
    send_queue();
    *reply = win + GB_HALF / 4;
    return regs[REG_REPLY];
}

void gb_bytes(u32 *dst, const void *src, u32 n)
{
    memcpy(dst, src, n);
    if (n & 3)
        memset((u8 *)dst + n, 0, 4 - (n & 3));
}

void gb_logv(const char *text, u32 a, u32 b, u32 c)
{
    u32 n = strlen(text), *p;
    if (n > 1024)
        n = 1024;
    gb_lock();
    p = gb_put(GB_LOG, 4 + GB_PAD(n));
    p[0] = n; p[1] = a; p[2] = b; p[3] = c;
    gb_bytes(p + 4, text, n);
    gb_flush();
    gb_unlock();
}

void gb_log(const char *text)
{
    gb_logv(text, 0, 0, 0);
}
