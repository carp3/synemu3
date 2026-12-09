/* SPDX-License-Identifier: GPL-2.0-or-later */
/* LD_PRELOAD helper: ANI_QuickAnimationPlayer (and others) log through trace_logf (kernel trace events),
   which nothing reads in the emulator. This prints them to stderr instead. */
typedef __builtin_va_list va_list;
extern int vsnprintf(char *, unsigned long, const char *, va_list);
extern int write(int, const void *, unsigned);
int trace_logf(int code, const char *fmt, ...) {
    char b[512]; va_list ap; int n;
    __builtin_va_start(ap, fmt); n = vsnprintf(b, sizeof b - 2, fmt, ap); __builtin_va_end(ap);
    if (n < 0) return 0; if (n > (int)sizeof b - 2) n = sizeof b - 2;
    if (!n || b[n - 1] != '\n') b[n++] = '\n';
    write(2, b, n); return 0;
}
