/* SPDX-License-Identifier: GPL-2.0-or-later */
/* GNSS stand-in: libagnss.so.1 for NAV_Manager.
 *
 * On the unit, NAV_Manager gets its GNSS fixes from the TI WiLink8 GNSS core: devproxy talks to the chip over
 * /dev/sergps5, agnss_connect serves positions on /dev/socket/agnss_connect, and NAV_Manager's GPS thread reaches it
 * through libagnss.so.1: ti_agnss_lcs_init(0, &ops, &callbacks) then `while (ti_agnss_lcs_work(h) >= 0);`.
 * The WiLink is not emulated, so this library (same soname, earlier in LD_LIBRARY_PATH via /proc/boot) answers
 * NAV_Manager itself: every second it asks glhost for the position set in the web UI (GB_GPS, out/glctl/gps.json)
 * and calls the user callbacks ue_loc_results (TI gnss_pos_result) and ue_nmea_report (GGA/RMC, used for phone
 * projection). NAV_Manager imports only ti_agnss_lcs_init/work; any other init type is passed to the original
 * library, which the build copies to libagnsT.so.1 (soname patched, agnss_orig.py). This one lists it as
 * DT_NEEDED so its other exports (dbg_* used by libassist.so.1) stay visible.
 *
 * Layouts are from the DWARF in Ford's libagnss.so.1 (TI NaviLink 8.5.3, include/connect/gnss_lcs_common.h).
 * NAV_Manager (NavGpsGNSS::dev_loc_results) drops a result unless contents&3 == 0 and time_sec/time_usec is within
 * 800 ms of its gettimeofday(); latitude = lat_deg_by_2p8 * 180 / 2^32, longitude = lon_deg_by_2p8 * 180 / 2^31. */
#include "gb.h"
typedef short s16;

struct timeval { long tv_sec; long tv_usec; };
extern int gettimeofday(struct timeval*, void*);
extern void *dlopen(const char*, int);
extern void *dlsym(void*, const char*);

typedef int (*fn)();
/* agnss_lcs_pvdr_ops: hnd + 16 functions (loc_start ... dev_plt) */
struct lcs_if { void *hnd; fn f[16]; };
/* agnss_lcs_user_ops */
struct lcs_cb { void *hnd; fn need_assist, decoded_aid, loc_results, nmea_report, aux_info4sv, service_ctl,
                decl_dev_param, cw_test_results, recovery_ind; };

/* gnss_pos_result (1544 bytes): offsets used here */
enum { POS_SIZE = 1544, P_CONTENTS = 0x000, P_TID = 0x564, P_REF_SECS = 0x568, P_REF_MSEC = 0x56c, P_UTC_SECS = 0x570,
       P_UTC_MSEC = 0x574, P_FIX_TYPE = 0x578, P_POS_BITS = 0x57c, P_UTC_OFF = 0x581, P_WEEK = 0x582, P_SHAPE = 0x598, P_LAT_SIGN = 0x59c,
       P_LAT_N = 0x5a0, P_LON_N = 0x5a4, P_LAT_DEG = 0x5a8, P_LON_DEG = 0x5ac, P_ALT_DIR = 0x5b0, P_ALT_N = 0x5b4,
       P_UNC_MAJ = 0x5b6, P_UNC_MIN = 0x5b7, P_UNC_ALT = 0x5b9, P_ALT_MSL = 0x5c0, P_EAST_UNC = 0x5c8,
       P_NORTH_UNC = 0x5cc, P_VERT_UNC = 0x5d0, P_CONF = 0x5d4, P_VEL_TYPE = 0x5d8, P_VEL_BEARING = 0x5dc,
       P_VEL_HSPEED = 0x5e0, P_VEL_HUNC = 0x5ec, P_DOP = 0x5f8,
       P_TIME_SEC = 0x5fc, P_TIME_USEC = 0x600 };
enum { FIX_3D = 4, SHAPE_ELL_ALT_UNC = 9, NMEA_GGA = 0, NMEA_RMC = 4 };
#define MAGIC 0x53334750u   /* "PG3S" */

static struct { u32 magic; struct lcs_cb cb; } fake;
static struct lcs_if *fake_if;
static void *real_lib;
static int ok(void) { return 0; }

static void *real(const char *name) {
  if (!real_lib) real_lib = dlopen("libagnsT.so.1", 0x0002 /* RTLD_NOW */);
  return real_lib ? dlsym(real_lib, name) : NULL;
}

/* Dead-reckoning timetags. NAV_Manager stamps every DR input set with *NavManager::m_VAddr_GPTIMER2_TCRR, its
 * mapping of OMAP GPTIMER2's counter (1 ms ticks). That timer is shared with the storage driver and QEMU leaves it
 * unmodelled (a running counter there breaks eMMC timeouts), so it reads a constant and the DR engine rejected all
 * input ("Zero timetag"). Point NAV's pointer at a millisecond counter of our own instead; NAV only ever reads it. */
struct timespec { long tv_sec; long tv_nsec; };
extern int clock_gettime(int, struct timespec*);
extern int pthread_create(void*, const void*, void *(*)(void*), void*);
static volatile u32 tick_ms;
static void *ticker(void *arg) {
  (void)arg;
  void *self = dlopen(NULL, 0x0002 /* RTLD_NOW */);
  volatile u32 **tcrr = self ? dlsym(self, "_ZN10NavManager21m_VAddr_GPTIMER2_TCRRE") : NULL;
  for (;;) {
    struct timespec ts; clock_gettime(2 /* CLOCK_MONOTONIC */, &ts);
    tick_ms = (u32)ts.tv_sec * 1000u + (u32)(ts.tv_nsec / 1000000);
    if (tcrr && *tcrr != &tick_ms) *tcrr = &tick_ms;     /* NAV maps the timer at start-up: (re)claim it */
    usleep(2000);
  }
  return NULL;
}

void *ti_agnss_lcs_init(int type, struct lcs_if *ifp, const struct lcs_cb *cbp) {
  if (type != 0) { void *(*r)(int, void*, const void*) = real("ti_agnss_lcs_init"); return r ? r(type, ifp, cbp) : NULL; }
  { static int started; u32 tid; if (!started) { started = 1; pthread_create(&tid, NULL, ticker, NULL); } }
  fake.magic = MAGIC; fake.cb = *cbp; fake_if = ifp;
  ifp->hnd = &fake;
  for (int i = 0; i < 16; i++) ifp->f[i] = ok;     /* loc_start, set_loc_instruct, ... all succeed */
  return &fake;
}

/* ---- tiny formatting helpers (freestanding: no printf with doubles) ---- */
static char *put(char *p, const char *s) { while (*s) *p++ = *s++; return p; }
static char *num(char *p, u32 v, int width) {
  char t[12]; int n = 0; do { t[n++] = '0' + v % 10; v /= 10; } while (v || n < width);
  while (n) *p++ = t[--n]; return p;
}
/* NMEA ddmm.mmmmm / dddmm.mmmmm from degrees * 1e7 */
static char *nmea_coord(char *p, int e7, int degw, char pos, char neg) {
  u32 a = e7 < 0 ? (u32)-e7 : (u32)e7, deg = a / 10000000u;
  unsigned long long min5 = (unsigned long long)(a % 10000000u) * 60u / 100u;   /* minutes * 1e5 */
  p = num(p, deg, degw); p = num(p, (u32)(min5 / 100000u), 2); *p++ = '.'; p = num(p, (u32)(min5 % 100000u), 5);
  *p++ = ','; *p++ = e7 < 0 ? neg : pos; return p;
}
static char *finish(char *b, char *p) {   /* "*hh\r\n" checksum over the text between '$' and '*' */
  u8 c = 0; for (char *q = b + 1; q < p; q++) c ^= (u8)*q;
  const char *hx = "0123456789ABCDEF"; *p++ = '*'; *p++ = hx[c >> 4]; *p++ = hx[c & 15]; *p++ = '\r'; *p++ = '\n'; *p = 0;
  return p;
}
static void civil(u32 days, u32 *y, u32 *m, u32 *d) {     /* days since 1970-01-01 -> date */
  int z = (int)days + 719468, era = z / 146097, doe = z - era * 146097;
  int yoe = (doe - doe / 1460 + doe / 36524 - doe / 146096) / 365, doy = doe - (365 * yoe + yoe / 4 - yoe / 100);
  int mp = (5 * doy + 2) / 153; *d = doy - (153 * mp + 2) / 5 + 1; *m = mp < 10 ? mp + 3 : mp - 9;
  *y = yoe + era * 400 + (*m <= 2);
}

static u8 pos[POS_SIZE] __attribute__((aligned(8)));
static u8 zeros[4 * 1392] __attribute__((aligned(8)));   /* empty GLONASS/GANSS measurement reports */

/* Synthetic GPS sky: NAV_Manager only trusts a fix that names its satellites. dev_aux_info4sv takes the
   used-in-fix mask from gps_desc.pos_bits (bit n = svid n, svid = PRN - 1) and dev_loc_results counts
   gps_msr_result.n_sat entries of gps_msr_info, flagging those whose bit is set. Layouts from the DWARF. */
enum { NSAT = 8, MSR_SIZE = 1392, M_HACC = 0x560, M_VACC = 0x561, M_REF_SECS = 0x564, M_REF_MSEC = 0x568,
       M_NSAT = 0x56c, MI_SIZE = 0x30, AUX_SIZE = 0x14 };
static const u8 sky_prn[NSAT] = { 2, 5, 7, 12, 15, 19, 24, 29 };
static const u16 sky_az[NSAT] = { 40, 95, 150, 200, 255, 310, 10, 170 };
static const s16 sky_el[NSAT] = { 65, 40, 25, 55, 30, 70, 20, 45 };
static u8 msr[MSR_SIZE] __attribute__((aligned(8)));
static u8 msr_info[NSAT * MI_SIZE] __attribute__((aligned(8)));
static struct { u8 num_sats; u32 eph_bits, alm_bits, pos_bits; u8 num_sbas; } gps_desc, glo_desc;
static u8 aux_info[NSAT * AUX_SIZE] __attribute__((aligned(4)));
static u32 sky_mask(void) { u32 m = 0; for (int i = 0; i < NSAT; i++) m |= 1u << (sky_prn[i] - 1); return m; }
static void sky_fill(u32 tow, u32 ms) {
  memset(msr, 0, sizeof msr); memset(msr_info, 0, sizeof msr_info); memset(aux_info, 0, sizeof aux_info);
  msr[M_HACC] = 5; msr[M_VACC] = 10; *(u32*)(msr + M_REF_SECS) = tow; *(u32*)(msr + M_REF_MSEC) = tow * 1000u + ms;
  msr[M_NSAT] = NSAT;
  for (int i = 0; i < NSAT; i++) {
    u8 *m = msr_info + i * MI_SIZE, *a = aux_info + i * AUX_SIZE; u8 cn0 = (u8)(38 + (i * 3) % 9);
    m[0x00] = sky_prn[i] - 1; m[0x01] = cn0; *(float*)(m + 0x04) = 0.0f;              /* svid, c_no, doppler */
    *(double*)(m + 0x08) = 2.2e7; *(float*)(m + 0x10) = 3.0f; *(float*)(m + 0x14) = 0.5f; /* pseudorange, unc */
    m[0x18] = 1; m[0x19] = cn0; *(u16*)(m + 0x28) = sky_az[i]; *(s16*)(m + 0x2a) = sky_el[i];
    *(int*)(a + 0x00) = sky_prn[i]; *(u16*)(a + 0x04) = (u16)(cn0 * 10); *(u16*)(a + 0x06) = sky_az[i];
    *(s16*)(a + 0x08) = sky_el[i]; *(float*)(a + 0x0c) = -130.0f + cn0 - 40; a[0x10] = 1;
  }
  gps_desc.num_sats = NSAT; gps_desc.eph_bits = gps_desc.alm_bits = gps_desc.pos_bits = sky_mask();
}
#define W32(o, v) (*(u32*)(pos + (o)) = (u32)(v))
#define W16(o, v) (*(u16*)(pos + (o)) = (u16)(v))
#define W8(o, v)  (pos[o] = (u8)(v))
#define WF(o, v)  (*(float*)(pos + (o)) = (v))

/* Velocity from glhost (vel_gnss_info: type h_vel, bearing in degrees from true north, h_speed in m/s): IEEE float
   bits made on the host, since the firmware's libc lacks the AEABI float helpers; plus knots*10 and degrees*10 for
   NMEA. Without it SYNC's navigation saw a car standing still: no heading, GPS speed 0, and VS_CANShadow never sent
   APIMGPS_Data_Nav_2 (CAN 0x463), where the instrument cluster takes its compass from. */
struct vel { u32 speed_f, course_f, knots10, course10; };

static void report(int lat_e7, int lon_e7, u32 utc, u32 ms, const struct vel *v) {
  struct timeval tv; gettimeofday(&tv, NULL);
  u32 gps = utc - 315964800u + 18u, week = gps / 604800u, tow = gps % 604800u;   /* GPS time, 18 leap seconds */
  memset(pos, 0, sizeof pos);
  W32(P_CONTENTS, 0); W32(P_TID, 0); W32(P_REF_SECS, tow); W32(P_REF_MSEC, tow * 1000u + ms);
  W32(P_UTC_SECS, utc); W16(P_UTC_MSEC, ms); W32(P_FIX_TYPE, FIX_3D); W8(P_UTC_OFF, 18); W16(P_WEEK, week);
  W32(P_SHAPE, SHAPE_ELL_ALT_UNC); W32(P_LAT_SIGN, lat_e7 < 0);
  { long long a = lat_e7 < 0 ? -(long long)lat_e7 : lat_e7;
    W32(P_LAT_N, (u32)(a * 8388608LL / 900000000LL));                         /* |lat| / 90 * 2^23 */
    W32(P_LON_N, (int)((long long)lon_e7 * 16777216LL / 3600000000LL)); }     /* lon / 360 * 2^24 */
  W32(P_LAT_DEG, (int)((long long)lat_e7 * 4294967296LL / 1800000000LL));     /* lat * 2^32 / 180 */
  W32(P_LON_DEG, (int)((long long)lon_e7 * 2147483648LL / 1800000000LL));     /* lon * 2^31 / 180 */
  W32(P_ALT_DIR, 0); W16(P_ALT_N, 50); *(double*)(pos + P_ALT_MSL) = 50.0;
  W8(P_UNC_MAJ, 5); W8(P_UNC_MIN, 5); W8(P_UNC_ALT, 10);                       /* 10*(1.1^5-1) = 6 m */
  WF(P_EAST_UNC, 5.0f); WF(P_NORTH_UNC, 5.0f); WF(P_VERT_UNC, 8.0f); W8(P_CONF, 68);
  W32(P_VEL_TYPE, 0); W32(P_VEL_BEARING, v->course_f); W32(P_VEL_HSPEED, v->speed_f);   /* h_vel */
  W8(P_VEL_HUNC, 1);
  W8(P_DOP, 10); W8(P_DOP + 1, 10); W8(P_DOP + 2, 10); W8(P_DOP + 3, 10);
  W32(P_TIME_SEC, tv.tv_sec); W32(P_TIME_USEC, tv.tv_usec);
  W32(P_POS_BITS, sky_mask());                                                 /* satellites used in the fix */
  sky_fill(tow, ms);
  if (fake.cb.aux_info4sv) fake.cb.aux_info4sv(fake.cb.hnd, &gps_desc, aux_info, &glo_desc, zeros);
  if (fake.cb.loc_results) fake.cb.loc_results(fake.cb.hnd, pos, msr, msr_info, zeros + 1392, zeros);

  if (!fake.cb.nmea_report) return;
  char b[128], *p; u32 sod = utc % 86400u, y, mo, d; civil(utc / 86400u, &y, &mo, &d);
  p = put(b, "$GPGGA,"); p = num(p, sod / 3600, 2); p = num(p, sod / 60 % 60, 2); p = num(p, sod % 60, 2);
  *p++ = '.'; p = num(p, ms / 10, 2); *p++ = ',';
  p = nmea_coord(p, lat_e7, 2, 'N', 'S'); *p++ = ','; p = nmea_coord(p, lon_e7, 3, 'E', 'W');
  p = put(p, ",1,08,1.0,50.0,M,0.0,M,,"); p = finish(b, p);
  fake.cb.nmea_report(fake.cb.hnd, NMEA_GGA, b, (int)(p - b));
  p = put(b, "$GPRMC,"); p = num(p, sod / 3600, 2); p = num(p, sod / 60 % 60, 2); p = num(p, sod % 60, 2);
  *p++ = '.'; p = num(p, ms / 10, 2); p = put(p, ",A,");
  p = nmea_coord(p, lat_e7, 2, 'N', 'S'); *p++ = ','; p = nmea_coord(p, lon_e7, 3, 'E', 'W');
  *p++ = ','; p = num(p, v->knots10 / 10, 1); *p++ = '.'; p = num(p, v->knots10 % 10, 1);   /* speed, knots */
  *p++ = ','; p = num(p, v->course10 / 10, 1); *p++ = '.'; p = num(p, v->course10 % 10, 1);  /* course, degrees */
  *p++ = ','; p = num(p, d, 2); p = num(p, mo, 2); p = num(p, y % 100, 2); p = put(p, ",,,A"); p = finish(b, p);
  fake.cb.nmea_report(fake.cb.hnd, NMEA_RMC, b, (int)(p - b));
}

int ti_agnss_lcs_work(void *h) {
  if (h != &fake) { int (*r)(void*) = real("ti_agnss_lcs_work"); return r ? r(h) : -1; }
  usleep(1000000);
  const u32 *rep; u32 g[9] = {0};      /* glhost up to v0.6.1 sends 5 words (no velocity: standing still) */
  gb_lock(); gb_put(GB_GPS, 0); u32 n = gb_call(&rep);
  if (n >= 5 * 4) memcpy(g, rep, n < sizeof g ? n : sizeof g); gb_unlock();
  struct vel v = { g[5], g[6], g[7], g[8] };
  if (g[0]) report((int)g[1], (int)g[2], g[3], g[4], &v);
  return 0;
}
