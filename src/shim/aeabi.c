/* SPDX-License-Identifier: GPL-2.0-or-later */
/* ARM EABI helpers clang may emit that Ford's libc.so.3 does not export. */
extern void *memset(void*,int,unsigned long); extern void *memcpy(void*,const void*,unsigned long);
void __aeabi_memclr(void *d, unsigned long n) { memset(d, 0, n); }
void __aeabi_memclr4(void *d, unsigned long n) { memset(d, 0, n); }
void __aeabi_memclr8(void *d, unsigned long n) { memset(d, 0, n); }
extern void *memmove(void*,const void*,unsigned long);
void __aeabi_memcpy(void *d, const void *s, unsigned long n) { memcpy(d, s, n); }
void __aeabi_memcpy4(void *d, const void *s, unsigned long n) { memcpy(d, s, n); }
void __aeabi_memcpy8(void *d, const void *s, unsigned long n) { memcpy(d, s, n); }
void __aeabi_memmove(void *d, const void *s, unsigned long n) { memmove(d, s, n); }
void __aeabi_memmove4(void *d, const void *s, unsigned long n) { memmove(d, s, n); }
void __aeabi_memmove8(void *d, const void *s, unsigned long n) { memmove(d, s, n); }
void __aeabi_memset(void *d, unsigned long n, int c) { memset(d, c, n); }
void __aeabi_memset4(void *d, unsigned long n, int c) { memset(d, c, n); }
void __aeabi_memset8(void *d, unsigned long n, int c) { memset(d, c, n); }
