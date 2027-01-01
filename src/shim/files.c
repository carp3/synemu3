/* SPDX-License-Identifier: GPL-2.0-or-later
 * synemu-files: the unit's side of the web file manager. It serves file requests from the host over the file pipe of
 * the board model (registers at 0x7ff01000, a 512 KiB window at 0x7ff80000; see fp_init in the QEMU patch) and polls:
 * every millisecond for two seconds after the last request, then ten times a second.
 *
 * Frames, little-endian. Request: 'SYFQ', id, op, length, payload. Reply: 'SYFR', id, status (0 or -errno), length,
 * payload. Paths are NUL-terminated.
 *   1 PING                                     -> "synemu-files <version>"
 *   2 LIST  path                               -> entries (see put_entry)
 *   3 STAT  path                               -> one entry
 *   4 READ  u64 offset, u32 count, path        -> data
 *   5 WRITE u64 offset, u32 flags, path, data  -> u32 written   (flags 1: create or truncate first)
 *   6 MKDIR path
 *   7 REMOVE u32 flags, path                   (flags 1: a folder with everything in it)
 *   8 RENAME from, to
 *   9 LOAD                                     -> u64 now, u64 idle time of CPU 0, u64 of CPU 1 (ns), u64 free memory (bytes)
 *  10 NET   u32 what                          -> text: 0 the open ports (netstat -an), 1 the routes (netstat -rn),
 *                                                 2 is the firewall on (pfctl -s info), 3 its rules (pfctl -s rules)
 * Built as a plain executable against a stand-in libc.so.3 (build.sh), like the guest libraries. */
typedef unsigned char u8;
typedef unsigned short u16;
typedef unsigned int u32;
typedef unsigned long long u64;
typedef long long s64;
typedef unsigned int size_t;

void *mmap_device_memory(void *addr, size_t len, int prot, int flags, u64 physical);
int open(const char *path, int flags, ...);
int close(int fd);
int read(int fd, void *b, size_t n);
int write(int fd, const void *b, size_t n);
s64 lseek64(int fd, s64 off, int whence);
int lstat(const char *path, void *st);
int stat(const char *path, void *st);
int readlink(const char *path, char *b, size_t n);
void *opendir(const char *path);
void *readdir(void *d);
int closedir(void *d);
int mkdir(const char *path, int mode);
int unlink(const char *path);
int rmdir(const char *path);
int rename(const char *a, const char *b);
int delay(unsigned ms);
int ClockTime(int id, const u64 *new_time, u64 *old_time);
int ClockId(int pid, int tid);
int spawn(const char *path, int fd_count, const int *fd_map, const void *inherit, char *const *argv, char *const *envp);
int waitpid(int pid, int *status, int options);
int *__get_errno_ptr(void);
void *memcpy(void *d, const void *s, size_t n);
void *memmove(void *d, const void *s, size_t n);
size_t strlen(const char *s);

#define VERSION   "3"
#define REGS_PHYS 0x7ff01000ULL
#define WIN_PHYS  0x7ff80000ULL
#define WIN       0x80000u
#define MAXIO     0x40000u            /* largest READ / WRITE payload */
#define O_RDONLY  0
#define O_WRONLY  1
#define O_CREAT   0x100
#define O_TRUNC   0x200

static volatile u32 *regs;
static u8 *win;
static u8 inbuf[3 * WIN];
static u32 inlen;
static u8 out[MAXIO + 65536];
static u32 olen;

static u32 get32(const u8 *p) { return p[0] | p[1] << 8 | p[2] << 16 | (u32)p[3] << 24; }
static void put(const void *p, u32 n) { if (olen + n <= sizeof out) { memcpy(out + olen, p, n); olen += n; } }
static void put32(u32 v) { put(&v, 4); }
static void put64(u64 v) { put(&v, 8); }
static void put16(u16 v) { put(&v, 2); }

static void push(const u8 *p, u32 n)
{
    while (n) {
        u32 k = n < WIN ? n : WIN;
        memcpy(win, p, k);
        regs[3] = k;
        p += k;
        n -= k;
    }
}

/* QNX struct stat (32-bit offsets): ino 0, ino_hi 4, size 8, size_hi 12, ..., mtime 32, mode 44 */
static void put_entry(const char *dir, const char *name)
{
    static char path[1024], link[1024];
    static u8 st[128];
    u32 mode, n = strlen(name), ln = 0, dl = dir ? strlen(dir) : 0;
    if (dir) {
        if (dl + n + 2 > sizeof path)
            return;
        memcpy(path, dir, dl);
        if (dl && path[dl - 1] != '/')
            path[dl++] = '/';
        memcpy(path + dl, name, n + 1);
    } else {
        memcpy(path, name, n + 1);
    }
    if (lstat(path, st) != 0) {
        put16(0xffff);                                       /* unreadable entry: name only */
        put16(n), put(name, n);
        return;
    }
    mode = get32(st + 44);
    if ((mode & 0xf000) == 0xa000) {
        int r = readlink(path, link, sizeof link);
        ln = r > 0 ? r : 0;
    }
    put16(0);
    put32(mode), put64(get32(st + 8) | (u64)get32(st + 12) << 32), put32(get32(st + 32));
    put16(n), put(name, n), put16(ln), put(link, ln);
}

static int err(void) { return -*__get_errno_ptr(); }

static int list(const char *path)
{
    void *d = opendir(path);
    u8 *e;
    if (!d)
        return err();
    while ((e = readdir(d)) != 0 && olen < sizeof out - 4096) {
        /* struct dirent: d_ino(+hi), d_offset(+hi), d_reclen, d_namelen, d_name */
        const char *nm = (const char *)e + 20;
        if (nm[0] == '.' && (nm[1] == 0 || (nm[1] == '.' && nm[2] == 0)))
            continue;
        put_entry(path, nm);
    }
    closedir(d);
    return 0;
}

static int remove_all(char *path, u32 len, int depth)
{
    static u8 st[128];
    if (lstat(path, st) != 0)
        return err();
    if ((get32(st + 44) & 0xf000) != 0x4000)
        return unlink(path) ? err() : 0;
    if (depth < 64) {
        void *d = opendir(path);
        u8 *e;
        int r = 0;
        if (!d)
            return err();
        while ((e = readdir(d)) != 0) {
            const char *nm = (const char *)e + 20;
            u32 n = strlen(nm);
            if (nm[0] == '.' && (nm[1] == 0 || (nm[1] == '.' && nm[2] == 0)))
                continue;
            if (len + n + 2 > 1024) { r = -36; break; }       /* ENAMETOOLONG */
            path[len] = '/';
            memcpy(path + len + 1, nm, n + 1);
            r = remove_all(path, len + 1 + n, depth + 1);
            path[len] = 0;
            if (r)
                break;
        }
        closedir(d);
        if (r)
            return r;
    }
    return rmdir(path) ? err() : 0;
}

/* The kernel's idle threads are the first threads of process 1, one per CPU: what they run is what the CPU has left.
 * /proc reports the free memory as its size. */
static int load(void)
{
    static u8 st[128];
    static u64 t[3];
    int i;
    for (i = 0; i < 3; i++) {
        int id = i ? ClockId(1, i) : 2;                      /* 2: CLOCK_MONOTONIC */
        if (id == -1 || ClockTime(id, 0, &t[i]) == -1)
            return err();
    }
    if (stat("/proc", st))
        return err();
    put(t, sizeof t);
    put64(get32(st + 8) | (u64)get32(st + 12) << 32);
    return 0;
}

/* What the unit's own netstat and pfctl print. Only these four commands, which change nothing. */
static int net(u32 what)
{
    static const char tmp[] = "/dev/shmem/synemu-net";
    static char *cmd[4][5] = { { "netstat", "-an", "-f", "inet", 0 }, { "netstat", "-rn", "-f", "inet", 0 },
                               { "pfctl", "-s", "info", 0 }, { "pfctl", "-s", "rules", 0 } };
    static char *envp[] = { "PATH=/proc/boot:/bin:/usr/bin", "LD_LIBRARY_PATH=/fs/mp/usr/lib:/fs/mp/lib:/usr/lib:/lib", 0 };
    int fd, pid, k, map[3], status = 0;
    if (what > 3)
        return -22;
    fd = open(tmp, O_WRONLY | O_CREAT | O_TRUNC, 0600);
    if (fd < 0)
        return err();
    map[0] = map[1] = map[2] = fd;
    pid = spawn(what < 2 ? "/fs/mp/usr/bin/netstat" : "/fs/mp/sbin/pfctl", 3, map, 0, cmd[what], envp);
    k = pid == -1 ? err() : 0;
    close(fd);
    if (pid != -1)
        waitpid(pid, &status, 0);
    fd = k ? -1 : open(tmp, O_RDONLY);
    while (fd >= 0 && olen < MAXIO && (k = read(fd, out + olen, MAXIO - olen)) > 0)
        olen += k;
    if (fd >= 0)
        close(fd);
    unlink(tmp);
    return k < 0 ? k == -1 ? -5 : k : status ? -5 : 0;
}

static int handle(u32 op, u8 *p, u32 n)
{
    p[n] = 0;                                                /* paths always end (main() restores the byte) */
    switch (op) {
    case 1: put("synemu-files " VERSION, 14); return 0;
    case 2: return list((char *)p);
    case 3: { static u8 st[128]; if (lstat((char *)p, st)) return err(); put_entry(0, (char *)p); return 0; }
    case 4: {
        u64 off = get32(p) | (u64)get32(p + 4) << 32;
        u32 cnt = get32(p + 8), got = 0;
        int fd = open((char *)p + 12, O_RDONLY), r = 0;
        if (fd < 0)
            return err();
        if (cnt > MAXIO)
            cnt = MAXIO;
        if (lseek64(fd, off, 0) < 0)
            r = err();
        while (!r && got < cnt) {
            int k = read(fd, out + olen + got, cnt - got);
            if (k < 0) r = err();
            if (k <= 0) break;
            got += k;
        }
        close(fd);
        olen += got;
        return r;
    }
    case 5: {
        u64 off = get32(p) | (u64)get32(p + 4) << 32;
        u32 flags = get32(p + 8), pl = strlen((char *)p + 12), done = 0;
        u8 *data = p + 12 + pl + 1;
        u32 dn = n - 12 - pl - 1;
        int fd, r = 0;
        if (12 + pl + 1 > n)
            return -22;
        fd = open((char *)p + 12, O_WRONLY | (flags & 1 ? O_CREAT | O_TRUNC : 0), 0644);
        if (fd < 0)
            return err();
        if (lseek64(fd, off, 0) < 0)
            r = err();
        while (!r && done < dn) {
            int k = write(fd, data + done, dn - done);
            if (k <= 0) { r = k < 0 ? err() : -28; break; }
            done += k;
        }
        if (close(fd) && !r)
            r = err();
        put32(done);
        return r;
    }
    case 6: return mkdir((char *)p, 0777) ? err() : 0;
    case 7: {
        static char path[1024];
        u32 flags = get32(p), pl = strlen((char *)p + 4);
        if (pl + 1 > sizeof path)
            return -36;
        memcpy(path, p + 4, pl + 1);
        if (flags & 1)
            return remove_all(path, pl, 0);
        if (unlink(path) == 0)
            return 0;
        return rmdir(path) ? err() : 0;
    }
    case 8: { char *a = (char *)p; return rename(a, a + strlen(a) + 1) ? err() : 0; }
    case 9: return load();
    case 10: return n < 4 ? -22 : net(get32(p));
    }
    return -48;                                              /* ENOTSUP */
}

int main(void)
{
    u32 gen, idle = 0;
    void *r = mmap_device_memory(0, 0x1000, 0xb00, 0, REGS_PHYS);
    void *w = mmap_device_memory(0, WIN, 0x300, 0, WIN_PHYS);
    if (r == (void *)-1 || w == (void *)-1)
        return 1;
    regs = r;
    win = w;
    if (regs[0] != 0x31465953)                               /* 'SYF1': no file pipe in this QEMU */
        return 1;
    gen = regs[4];
    for (;;) {
        u32 got = 0, busy = 0, room = sizeof inbuf - 1 - inlen;
        if (regs[4] != gen) {                                /* the host connected again: drop half a request */
            gen = regs[4];
            inlen = 0;
        }
        if (regs[1] && room) {
            regs[2] = room < WIN ? room : WIN;
            got = regs[2];
            memcpy(inbuf + inlen, win, got);
            inlen += got;
        }
        while (inlen >= 16) {
            u32 n = get32(inbuf + 12), id = get32(inbuf + 4), op = get32(inbuf + 8), st;
            if (get32(inbuf) != 0x51465953 || n > MAXIO + 2048) {  /* 'SYFQ' */
                inlen = 0;                                   /* lost track: the host times out and reconnects */
                break;
            }
            if (inlen < 16 + n)
                break;
            olen = 16;
            {
                u8 keep = inbuf[16 + n];                     /* handle() ends the payload with a 0: that byte may */
                st = handle(op, inbuf + 16, n);              /* already belong to the next request */
                inbuf[16 + n] = keep;
            }
            ((u32 *)out)[0] = 0x52465953;                    /* 'SYFR' */
            ((u32 *)out)[1] = id;
            ((u32 *)out)[2] = st;
            ((u32 *)out)[3] = olen - 16;
            push(out, olen);
            inlen -= 16 + n;
            if (inlen)
                memmove(inbuf, inbuf + 16 + n, inlen);
            busy |= op < 9;                                  /* the web page's meter must not cause load itself */
        }
        if (busy || inlen)
            idle = 0;                                        /* busy: no pause */
        else
            delay(++idle < 2000 ? 1 : 100);
    }
}

/* Program entry, as in the firmware's own programs: r0 = exit function from the loader, stack = argc, argv, envp,
 * auxv. _init_libc(argc, argv, envp, auxv, exitfunc), then exit(main()). */
void _init_libc(int argc, char **argv, char **envp, void *auxv, void (*exitfunc)(void));
void exit(int status);
__attribute__((naked, noreturn)) void _start(void)
{
    __asm__ volatile(
        "mov r4, r0\n"
        "ldr r0, [sp]\n"                     /* argc */
        "add r1, sp, #4\n"                   /* argv */
        "add r2, r1, r0, lsl #2\n"
        "add r2, r2, #4\n"                   /* envp */
        "mov r3, r2\n"
        "1: ldr r12, [r3], #4\n"
        "teq r12, #0\n"
        "bne 1b\n"                           /* r3 = auxv */
        "bic sp, sp, #7\n"
        "sub sp, sp, #8\n"
        "str r4, [sp]\n"                     /* 5th argument: exit function */
        "bl _init_libc\n"
        "add sp, sp, #8\n"
        "bl main\n"
        "bl exit\n");
}
