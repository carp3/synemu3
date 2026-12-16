#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""vmcu.py - stand-in for the SYNC 3 vehicle micro (VMCU) on the CCPU's /dev/ser2 (QEMU serial2, out/vmcu.sock).
Link framing: 0x00 <COBS/ZPE payload> 0x00 (the CCPU may interrupt a frame, see Deframer). Packet = 14 bytes header+data + 16-bit LE byte-sum.
Modes:  --echo   send every CCPU frame straight back (probe whether the link setup is symmetric)
"""
import struct, socket, subprocess, sys, time, os, argparse, json, queue, threading
here = os.path.dirname(os.path.abspath(__file__))

def zpe_decode(b):
    out = bytearray(); i = 0
    while i < len(b):
        c = b[i]; i += 1
        if 1 <= c <= 0xCF: out += b[i:i+c-1]; i += c-1; out += b'\0'
        elif c == 0xD0: out += b[i:i+207]; i += 207
        elif 0xD2 <= c <= 0xDF: out += b'\0' * (c - 0xD0)     # run of zeros (Ford variant; 0xD1 = see Deframer)
        elif c >= 0xE0: out += b[i:i+c-0xE0]; i += c-0xE0; out += b'\0\0'
        else: raise ValueError(f'bad code {c:#x}')
    if out and out[-1] == 0: out = out[:-1]          # implicit trailing zero
    return bytes(out)

def zpe_encode(data):
    data = bytes(data) + b'\0'; out = bytearray(); i = 0
    while i < len(data):
        j = data.find(b'\0', i)
        run = data[i:j]
        while len(run) >= 207: out.append(0xD0); out += run[:207]; run = run[207:]; i += 207
        i = j + 1
        if len(run) <= 31 and data[i:i+1] == b'\0' and i < len(data) - 0:   # zero pair
            out.append(0xE0 + len(run)); out += run; i += 1
        else:
            out.append(len(run) + 1); out += run
    return bytes(out)

IPC_PORTS = (0, 4, 8, 24, 28, 33, 34, 38, 63)

# AsBuilt: the VMCU owns the vehicle configuration and the CCPU (VS_DiagService) reads it at boot as OIDs on port 38.
sys.path.insert(0, os.path.join(here, 'web'))
import hostipc, features
import asbuilt                                            # config/asbuilt.json store (shared with the web UI)
_OIDMAP = {}
def oid_fields():
    """(major, minor) -> [(DE, byte, bit), ...] MSB first, from vmcu_oidmap.json (oidmap_build.py)"""
    if not _OIDMAP:
        with open(os.path.join(here, 'vmcu_oidmap.json')) as f:
            for fl in json.load(f)['fields']:
                if fl['bits']: _OIDMAP[(fl['major'], fl['minor'])] = [tuple(x) for x in fl['bits']]
    return _OIDMAP

# CAN IL (port 28). Signal ids are 0x0180xxxx | CAN-ID; a record is id32 + the 8 raw CAN data bytes.
# 0x3B3 BodyInformation_3: byte0 high nibble = Ignition_Status (1 off, 2 accessory, 4 run, 8 start).
IGN = {'off': 1, 'acc': 2, 'run': 4, 'start': 8}
# More of 0x3B3 (VS_CANShadow BodyInformation_3 decoder, 0x14b830): byte1 bit3 Key_In_Ignition_Stat;
# byte7 bit1 Delay_Accy, bit4 DrStatPsngr_B_Actl, bit5 DrStatDrv_B_Actl (1 = door ajar).
# SS_PowerManager watches Ignition_Status / Delay_Accy / DriverDoorStatus to decide on shutdown.
CAR = {'ign': 'run', 'door': 'closed', 'accy': 0, 'gear': 'P', 'speed': 0}
# 0x109 (powertrain: RPM b0-1, gear b2, speed b3-4, ignition b7) after stm32_can_sim; the gear codes are not
# verified against VS_CANShadow yet (its GearStrategy_0x* handlers are stubs on this build).
GEAR = {'P': 1, 'R': 2, 'N': 3, 'D': 4}
IGN_109 = {'off': 0x08, 'acc': 0x28, 'start': 0x48, 'run': 0x58}
def car_109():
    rpm = 0 if CAR['ign'] in ('off', 'acc') else int(800 + 30 * CAR['speed']) & 0xffff
    v = int(CAR['speed'] * 100) & 0xffff
    CAN_DATA[0x109] = bytes([rpm >> 8 & 0xff, rpm & 0xff, GEAR[CAR['gear']], v >> 8 & 0xff, v & 0xff, 0, 0, IGN_109[CAR['ign']]])
def car_3b3():
    b = bytearray(CAN_DATA[0x3B3])
    b[0] = IGN[CAR['ign']] << 4 | (b[0] & 0x0f)
    b[7] = (b[7] & ~0x22) | (0x20 if CAR['door'] == 'open' else 0) | (0x02 if CAR['accy'] else 0)
    CAN_DATA[0x3B3] = bytes(b)
def car_event(what, v):
    """body-control-module behaviour: ignition off starts accessory delay; opening the driver door ends it"""
    old = dict(CAR); CAR[what] = v
    if what == 'ign': CAR['accy'] = 1 if v == 'off' and old['ign'] != 'off' else (0 if v != 'off' else CAR['accy'])
    shutdown = what == 'door' and v == 'open' and CAR['ign'] == 'off' and old['door'] != 'open'
    if shutdown: CAR['accy'] = 0
    car_3b3(); car_109()
    open(os.path.join(here, 'out', 'vmcu_car.cur'), 'w').write(' '.join(f'{k}={CAR[k]}' for k in CAR))
    print(f'[vmcu] car {what} -> {v}: ign={CAR["ign"]} door={CAR["door"]} delay_accy={CAR["accy"]} 0x3B3={CAN_DATA[0x3B3].hex(" ")}', flush=True)
    return shutdown

# Power moding (VMCU side). SET_POWER_STATE / SET_PM_STATE pm_state values (SS_PowerManager senders 0x11e888..):
# 0 on, 1 standby (screen off, everything keeps running; 0 brings it back in seconds), 6 Suspend, 7 OFF, 8 Reboot.
#  - ignition off + driver door open (accessory delay ends): standby, like the car; after STANDBY_S the VMCU lets
#    it sleep (suspend). Unlock/Resume or ignition on: pm_state 0, instant.
#  - Suspend button: standby, then the SoC sleeps with RAM powered = QEMU frozen (HMP stop); Resume = HMP cont + 0.
#  - Shutdown button: pm_state 6; the CCPU closes its apps (~2-3 min here) and asks SET_PM_STATE(7) = OFF; the VMCU
#    acks and cuts power = QEMU quits. Wakeup = cold boot (web UI runs start.sh).
#  - A reboot the unit asks for itself (SET_PM_STATE(8), e.g. after a mod installed from USB): the VMCU power-cycles it.
#    Here QEMU quits and the emulator starts again (restart_later).
# out/vmcu_power: on | standby | suspending | shutting_down | suspended | off.
PM_ON, PM_STANDBY, PM_SUSPEND, PM_OFF, PM_REBOOT = 0, 1, 6, 7, 8
STANDBY_S = 600
SHUTDOWN_FALLBACK_S = 1200 if features.paced(features.load()) else 300
P = {'s': 'on', 'at': 0, 'then': None}
def restart_later():
    """start the emulator again once this process has ended (a unit that asked for a reboot). The start stops what is
    left first, and on Windows it kills a VMCU stand-in that still runs together with its process tree (this helper
    too): so the helper waits 5 s, while this process quits right after starting it."""
    try: ign = open(os.path.join(here, 'out', 'vmcu_ign.cur')).read().strip() or 'run'
    except OSError: ign = 'run'
    start = ([sys.executable, '-I', os.path.join(here, 'synemu.py'), 'start'] if hostipc.WINDOWS
             else ['bash', os.path.join(here, 'start.sh')]) + ['--ign', ign]
    code = 'import subprocess, sys, time; time.sleep(5); subprocess.run(sys.argv[1:])'
    with open(os.path.join(here, 'out', 'logs', 'wake.log'), 'ab') as log:
        subprocess.Popen([sys.executable, '-I', '-c', code] + start, cwd=here, stdin=subprocess.DEVNULL, stdout=log,
                         stderr=log, start_new_session=True,
                         creationflags=0x08 | 0x200 if hostipc.WINDOWS else 0)   # DETACHED_PROCESS | NEW_PROCESS_GROUP
    print('[vmcu] the unit reboots: the emulator starts again', flush=True)

def set_power(v):
    P['s'] = v; open(os.path.join(here, 'out', 'vmcu_power'), 'w').write(v); print(f'[vmcu] power -> {v}', flush=True)
    if v == 'off':                                   # the unit shut down cleanly: a new unit's state is kept (synemu.py)
        try: os.remove(os.path.join(here, 'out', 'state.new'))
        except OSError: pass
def monitor(cmd):
    # Read QEMU's greeting and its answer before closing: on Windows (TCP) a close with unread data is a reset, and
    # QEMU could drop the command it had not read yet ('quit' after power-off was lost; the stop then timed out).
    try:
        m = hostipc.connect('monitor'); m.settimeout(3)
        def until_prompt():
            b, t0 = b'', time.time()
            while b'(qemu)' not in b and time.time() - t0 < 3:
                d = m.recv(4096)
                if not d: break
                b += d
        until_prompt()
        m.sendall(cmd.encode() + b'\n')
        try: until_prompt()                         # 'quit' answers by closing the connection
        except OSError: pass
        m.close()
    except OSError as e: print('[vmcu] monitor:', e, flush=True)
def schedule(after, then): P['at'] = time.time() + after if after is not None else 0; P['then'] = then
CAN_DATA = {
    0x3B3: bytes.fromhex('4100 0000 4C00 E000'),   # stm32_can_sim: ignition run
    0x048: bytes.fromhex('0000 0000 0700 E000'),   # stm32_can_sim: wake
}
PUSHED = {}                                        # id32 -> last frame pushed (+ 'rr' round-robin index)
EMU = set()                                        # ids of emulated ECUs (audio head unit) pushed unasked
OVR = {}                                           # user overrides from the web CAN viewer: id -> 8 bytes
def frame(cid): return OVR.get(cid, CAN_DATA.get(cid))
# CAN viewer state (out/can_state.json): RX = frames the VMCU delivers to the CCPU, TX = what the CCPU transmits.
CANLOG = {'rx': {}, 'tx': {}, 'trace': [], 'polled': set()}
def can_log(d, cid, data):
    e = CANLOG[d].setdefault('%03X' % cid, {'n': 0, 't': 0, 'd': '', 'dt': 0})
    now = time.time(); e['dt'] = round(now - e['t'], 3) if e['t'] else 0
    e['n'] += 1; e['t'] = now; changed = e['d'] != data.hex().upper(); e['d'] = data.hex().upper()
    if changed or d == 'tx':
        CANLOG['trace'].append([round(now, 3), d, '%03X' % cid, e['d']]); del CANLOG['trace'][:-300]
# 0x084 GlobalClock_Data_HS3 (BCM global clock; VS_CANShadow decoder 0x14aca0, log names DispGlblClk*_No_Rq):
# decoded b0 year-2000, b2..3 day of year (big-endian), b4 minute, b5 second, b6 hour, b7 bit6 Adj_B_Rq;
# the decoder sees the record's 8 data bytes in reverse order (decoded byte i = sent byte 7-i).
# A Fiesta's AsBuilt (7D0-01-01 Clock Master = BCM) makes the APIM a clock slave: VS_Clock ignores the VMCU RTC
# and GPS and only takes the time from this frame (GblClk_DateTime_Send_Signals_Handler).
CLOCK = {'utc': False}
def car_clock(t):
    tm = time.gmtime(t) if CLOCK['utc'] else time.localtime(t)
    CAN_DATA[0x084] = bytes(reversed([tm.tm_year - 2000, 0, tm.tm_yday >> 8, tm.tm_yday & 0xff, tm.tm_min, tm.tm_sec, tm.tm_hour, 0]))
# Emulated audio head unit (ACU/AHU). In the car a separate radio module owns the amplifier; the APIM asks it for an
# audio source and waits for the answer (AudioModeResrcServer: AUDIO_ST_*_WAIT_REQUESTAUDIOSRC_RSP, else "Audio Off").
# Request = CCPU TX signals 0xC0 priority, 0xC1 source, 0xC2 requester, 0xC3 operation (5 GetAll, 1 Request,
# 2 Release, 3 ReleaseAll). Answer = 0x1E6 ACU_Response_Signals (decoded byte, lsb, width): AROperationType (0,2,3),
# ARResponse (0,5,3: 1 accepted, 4 resource-update status), ARAudioSource (1,0,4), ARRequesterSystem (1,4,1),
# RURequesterSystem (2,0,1), RUResRequestStatus (2,1,3: 4 granted), ARRequesterPriority (2,4,4),
# RURequesterPriority (3,0,4), RUAudioSource (3,4,4). Enums from AudioModeResrcServer strings (e_AmfmRadio = 0 ...).
AHU = {'req': {}, 'clear_at': 0.0}
def dec8(b): return bytes(reversed(b))              # decoded byte order -> record byte order
def ahu_tx(cid, data):
    if 0xC0 <= cid <= 0xC3 and data: AHU['req'][cid] = data[0]
    if cid in (0xFA, 0xFB, 0xFC, 0xFE) and data: AHU.setdefault('tu', {})[cid] = data[0]
    if cid == 0x120 and data and data[0] == 1: tuner_cmd(AHU.get('tu', {}))
def ahu_answer():
    r = AHU['req']; op = r.get(0xC3, 0)
    if not op: return
    src = r.get(0xC1, 12); prio = r.get(0xC0, 14); sysb = r.get(0xC2, 0) & 1
    resp = 4 if op in (4, 5) else 1
    # GetAll (5) is answered as a resource update: ARResponse 4 with AROperationType 0 (inactive) and the RU fields.
    # AudioModeResrcServer's init state (AUDIO_ST_INIT_WAIT_GETALLRESRCUP_RSP, HandleInitGetAllResrcUpResp) only
    # takes an update whose operation type is 0; with the request's op echoed it ignores the answer, keeps asking,
    # never requests a source, and the HMI's Audio tile stays "Loading".
    op_field = 0 if op in (4, 5) else op
    st = 4 if op == 1 else 1                       # granted / deallocated
    if op == 1 and src in (0, 2): AHU['on'] = True         # radio (AM/FM/DAB) playing
    elif op in (2, 3): AHU['on'] = False
    if src >= 12: src = 0
    CAN_DATA[0x1E6] = dec8([1 | op_field << 2 | resp << 5, src | sysb << 4, sysb | st << 1 | (prio & 15) << 4,
                            (prio & 15) | src << 4, 0, 0, 0, 0])
    EMU.add(0x1E6); AHU['clear_at'] = time.time() + 0.4; AHU['push'] = True; r.clear()
    print(f'[vmcu] AHU: op {op} src {src} prio {prio} -> response {resp}', flush=True)
# Tuner. The HMI's band/preset keys come as CCPU TX signals 0xFE (band: 1 FM, 5 AM, 7 DAB), 0xFA/0xFB/0xFC (preset),
# latched by a 0x120 pulse; it switches its page only when the radio reports a change. Status frames (decoded order):
# 0x2D5 ACU_Send_Signals: b0 CurrentRadioBand (1/2 = FM bank 1/2, 4+ = AM), b1 bits 2-3 InfotainmentAudio_St (1 = on),
# b4 bits 0-2 + b5 = frequency (FM: 76 MHz + n * 50 kHz); 0x1E9 = PS name (8 chars); 0x2DE = DAB tuner (b0
# CurrTURadioBand, SID b1..b3, b4 bit 7 SID valid); 0x2F5 b0 bits 4-7 CurrTUBand. Two demo stations, no AM.
TUNER = {'band': 'FM', 'fmbank': 1, 'n': 0}
FM_N = (100000 - 76000) // 50                       # 100.0 MHz
def tuner_frames():
    t = TUNER; t['n'] += 1
    if t['band'] == 'FM':
        CAN_DATA[0x2D5] = dec8([t['fmbank'], 0x04, 0, 0, FM_N >> 8, FM_N & 0xff, 0, 0])
        CAN_DATA[0x1E9] = dec8(list(b'DEMO FM '))
        CAN_DATA[0x2F5] = bytes(8)
    else:
        CAN_DATA[0x2DE] = dec8([2, 0xE1, 0xC2, 0xD0, 0x80, 0, 0, 0])
        CAN_DATA[0x2D5] = dec8([t['fmbank'], 0x04, 0, 0, 0, 0, 0, 0])
        CAN_DATA[0x1E9] = dec8(list(b'DEMO DAB'))
        CAN_DATA[0x2F5] = dec8([0x10, 0, 0, 0, 0, 0, 0, 0])
    EMU.update((0x2D5, 0x1E9, 0x2DE, 0x2F5)); AHU['push'] = True
def tuner_cmd(sig):
    band = sig.get(0xFE, 0)
    if band in (1, 7):
        TUNER['band'] = 'FM' if band == 1 else 'DAB'
        TUNER['fmbank'] = 3 - TUNER['fmbank']           # 1 <-> 2: the HMI acts on a change of CurrentRadioBand
        tuner_frames(); print(f"[vmcu] AHU tuner: {TUNER['band']}", flush=True)
# Faceplate (ICP on LIN, frame 0x002 ICPBtnStateRotary, decoded order): b1 BtnID_A, b5 low nibble Coding_A (1 pressed,
# 0 released), b7 low nibble VolumeCmd + 7, high nibble RotaryCmd + 7 (0x77 = knobs still). A release keeps the ID with
# coding 0 (an ID-0 frame reads as key "0" released and the HMI never sees the key go up). IDs (HMI_AL -> HMI key):
# 1-9 digits, 20 radio, 23 menu, 24 sound, 25 phone, 26 nav, 31 power, 50/51 seek down/up, 52 eject, 55 info,
# 58 mute, 76 play, 77 pause, 79 source, 80 display, 95 home, 102 play/pause.
ICP = {'id': 0, 'cod': 0, 'vol': 0, 'rot': 0, 'idle_at': 0.0, 'knob_at': 0.0}
def icp_frame():
    v = max(-7, min(8, ICP['vol'])) + 7; r = max(-7, min(8, ICP['rot'])) + 7
    CAN_DATA[0x002] = dec8([0, ICP['id'], 0, 0, 0, ICP['cod'], 0, r << 4 | v]); AHU['push'] = True
def icp_cmd(k, v):
    a = v.split()
    if k == 'icp':                                     # "icp 24 down" / "icp 24 up"
        ICP['id'] = int(a[0]); ICP['cod'] = 1 if a[1] == 'down' else 0
        ICP['idle_at'] = 0 if a[1] == 'down' else time.time() + 0.4
    else:                                              # "knob vol 2" / "knob tune -1"
        ICP['vol' if a[0] == 'vol' else 'rot'] = int(a[1]); ICP['knob_at'] = time.time() + 0.3
    icp_frame()
def icp_tick():
    now = time.time()
    if ICP['idle_at'] and now >= ICP['idle_at']: ICP['id'] = 0; ICP['idle_at'] = 0; icp_frame()
    if ICP['knob_at'] and now >= ICP['knob_at']: ICP['vol'] = ICP['rot'] = 0; ICP['knob_at'] = 0; icp_frame()
def ahu_tick():
    icp_tick()
    if AHU['clear_at'] and time.time() >= AHU['clear_at']:   # back to idle so the next answer is a change again
        CAN_DATA[0x1E6] = bytes(8); AHU['clear_at'] = 0
def can_record(sid):
    data = frame(sid & 0xffff) or bytes(8)
    if frame(sid & 0xffff) is not None: can_log('rx', sid & 0xffff, data)
    return list(struct.pack('<I', sid)) + list(data)
def parse_send_array(msg):
    """CCPU SEND_SIGNAL_ARRAY [02, st, tid16, nos16, (id32 0x0100xxxx, data)*]: the data length is per signal and not
    in the frame, so an entry ends where the next id32 (xx xx 00 01) starts"""
    nos = msg[4] | msg[5] << 8; p = 6; out = []
    for k in range(nos):
        if p + 4 > len(msg): break
        sid = struct.unpack_from('<I', bytes(msg), p)[0]; q = p + 5
        if k < nos - 1:
            while q + 4 <= len(msg) and not (msg[q + 2] == 0 and msg[q + 3] == 1): q += 1
        else: q = len(msg)
        out.append((sid & 0xffff, bytes(msg[p + 4:q]))); p = q
    return out
def write_can_state(extra):
    st = {'rx': CANLOG['rx'], 'tx': CANLOG['tx'], 'trace': CANLOG['trace'][-150:], 'car': CAR,
          'ovr': {'%03X' % k: v.hex().upper() for k, v in OVR.items()}, **extra}
    tmp = os.path.join(here, 'out', 'can_state.json.tmp')
    with open(tmp, 'w') as f: json.dump(st, f)
    try: hostipc.replace(tmp, os.path.join(here, 'out', 'can_state.json'))
    except PermissionError: pass                         # status only: the next cycle writes it again

def csum(p): s = sum(p) & 0xffff; return bytes([s & 0xff, s >> 8])

class Deframer:
    """CCPU frames from the raw byte stream. The CCPU interrupts a frame to send a more urgent one (an ack, a CAN
    request) and then continues it: the rest comes as a frame of its own that starts with 0xD1. The interruption falls
    between two code groups, so the pieces are joined still encoded. Interruptions can nest. Without this the long
    AsBuilt request (470 bytes, interrupted most often, above all on slow PCs) was lost and the link torn down."""
    def __init__(self): self.buf = bytearray(); self.parts = []; self.done = []; self.joined = 0; self.lost = 0
    @staticmethod
    def packet(fr):
        """decoded packet with its checksum, or None if the frame is not complete"""
        try: p = zpe_decode(fr)
        except (ValueError, IndexError): return None
        return p if len(p) >= 6 and csum(p[:-2]) == p[-2:] else None    # 4 bytes + checksum: the shortest there is
    def feed(self, data):
        *frames, rest = (bytes(self.buf) + data).split(b'\0')
        self.buf = bytearray(rest)
        for fr in frames:
            if not fr: continue
            p = self.packet(fr)
            if p is None and fr[0] == 0xD1:
                # The first part can pass for a complete frame: the checksum is a plain sum, and the unit counts its
                # messages up (98 7e 03 | 19 01: sum 0x119, but really message 0x19 of a longer frame). Then the part
                # that this one continues is among the last complete frames.
                for part in self.done[::-1] if not self.parts else ():
                    if (p := self.packet(part + fr[1:])) is not None: fr = part + fr[1:]; break
                else:
                    fr = (self.parts.pop() if self.parts else b'') + fr[1:]; p = self.packet(fr)
                self.joined += p is not None
            if p is not None: self.done = self.done[-3:] + [fr]; yield fr, p; continue
            self.parts.append(fr)                             # interrupted: the rest is still to come
            if len(self.parts) > 8:
                self.lost += 1; print('[vmcu] incomplete frame', self.parts.pop(0).hex(' '), flush=True)

def main():
    ap = argparse.ArgumentParser(); ap.add_argument('--echo', action='store_true'); ap.add_argument('--pm-state', type=int, default=0); ap.add_argument('--ign', choices=IGN, default='run'); a = ap.parse_args()
    CAR['ign'] = a.ign; CAR['accy'] = 0; car_3b3(); car_109(); set_power('on'); pm_tid = [0x40]
    icp_frame(); tuner_frames()                         # faceplate idle; emulated radio: on, FM 100.0 "DEMO FM"
    rtc = {'ofs': 0.0, 'next': 0}                       # VMCU RTC = host clock + ofs (web UI 'clock' sets ofs)
    last_state = 0
    open(os.path.join(here, 'out', 'vmcu_ign.cur'), 'w').write(a.ign)
    open(os.path.join(here, 'out', 'vmcu_car.cur'), 'w').write(' '.join(f'{k}={CAR[k]}' for k in CAR))
    def send(p, quiet=False):
        p = bytes(p); p += csum(p); s.sendall(b'\0' + zpe_encode(p) + b'\0')
        if not quiet: print(f'[vmcu] {time.time()-t0:7.2f} tx {p.hex(" ")}', flush=True)
    # which QEMU run this is: the boot stub run.py writes at every start (not the socket's inode: Linux hands a
    # new socket the inode of the one just removed, and a new unit then took over the old run's link state)
    qemu_id = lambda: os.stat(os.path.join(here, 'out', 'stub.bin')).st_mtime_ns
    def connect():
        while True:
            try: c = hostipc.connect('vmcu'); print('[vmcu] connected', flush=True); return c
            except OSError: time.sleep(0.5)
    s = connect()
    asbuilt_at = [0.0]                                     # when the unit's long AsBuilt request was answered (firstboot.py)
    deframer = Deframer(); t0 = time.time(); last_rx = 0.0; seen = {}; link_up = False; txseq = {}; subscribed = set(); last_can = 0; pm_sent = [False]; last_wd = 0; grant_at = 0; credit_logged = False
    # A restarted VMCU process (development) resumes the live link: the CCPU keeps it up and neither re-handshakes
    # nor re-subscribes, so link state, CAN subscriptions and per-port tx sequence numbers are kept in a file.
    lpath = os.path.join(here, 'out', 'vmcu_link.json')
    try:
        ls = json.load(open(lpath))
        if ls.get('sock') == qemu_id():     # same QEMU run only
            link_up = ls['link']; subscribed = set(ls['sub'])
            txseq = {int(k): v for k, v in ls['txseq'].items()}; pm_sent[0] = True; grant_at = time.time()
            print(f'[vmcu] resumed link state: {len(subscribed)} subscriptions', flush=True)
    except (OSError, ValueError, KeyError): pass
    # Keep the initial port 8 RTC, reply and power-on request for at most one retry.
    startup = []
    def send_data(port, msg, quiet=False):                # VMCU -> CCPU application message on a port
        sq = txseq.get(port, 0); txseq[port] = (sq + 1) & 0x7f
        packet = [port << 2, sq << 1] + list(msg)
        if port == 8 and a.pm_state == PM_ON:
            if (sq == len(startup) < 3 and msg[0] == (0x0a, 0x82, 0x02)[sq]
                    and (not pm_sent[0] or sq == 2)):
                startup.append(packet)
            else:
                startup.clear()
        send(packet, quiet=quiet and sq > 2)
    def cluster_tp(msg):
        """Port 33 = CAN display TP: VS_ClusterProxyServer -> VS_CANShadow -> SS_SCM_IPC send LBP packets (nav street,
        maneuver, caller id, media) to the instrument cluster. Replies the CCPU accepts (SS_SCM_IPC 0x108640):
        0x81 TP_OPEN_COMPLETE [81, tid, x16, status], 0x05 TP_SEND [05, hdl, seq16, len16, TA, LBP..] -> 0x85 TP_SEND_CONFIRM + 0x82 TP_SEND_COMPLETE, 0x86 close
        complete, 0x07 receive indicate. Every packet is appended to out/cluster.jsonl for the web UI."""
        tid = msg[1] if len(msg) > 1 else 0
        rec = {'t': round(time.time(), 3), 'id': msg[0], 'tid': tid, 'data': bytes(msg[2:]).hex()}
        try:
            with open(os.path.join(here, 'out', 'cluster.jsonl'), 'a') as f: f.write(json.dumps(rec) + '\n')
        except OSError: pass
        # VS_CANShadow 0x1727a4 takes the open status from the last byte (non-zero = failed) and byte 1 as handle
        if msg[0] == 0x01: send_data(33, [0x81, tid, 0x00, 0x00, 0x00])            # open: ok
        elif msg[0] == 0x05 and len(msg) >= 4:                                     # TP_SEND [05, hdl, seq16, len16, ..]
            sq = list(msg[2:4])                                                    # -> confirm + complete, seq echoed
            send_data(33, [0x85, tid] + sq + [0x00]); send_data(33, [0x82, tid] + sq + [0x00, 0x00])
        elif msg[0] == 0x06: send_data(33, [0x86, tid, 0x00, 0x00, 0x00])          # close
    def on_data(port, msg):
        if not msg: return                                # (an empty DATA frame crashed the VMCU)
        print(f'[vmcu] {time.time()-t0:7.2f} DATA port {port} msg {msg[0]:#04x} tid {msg[1] if len(msg) > 1 else 0} payload {bytes(msg[2:]).hex(" ")}', flush=True)
        if port == 8 and msg[0] == 0x82:                  # SET_PM_STATE -> SET_PM_STATE_COMPLETE(TID, status 0, PMAF 0)
            send_data(8, [0x82, msg[1], 0x00, 0x00])
            if not pm_sent[0]:                            # then tell the CCPU the vehicle is on: SET_POWER_STATE
                pm_sent[0] = True                         # (frame[5] = pm_state; 0 = wake/on, see PowerManager 0x13f9bc)
                send_data(8, [0x02, 0x01, 0x00, a.pm_state, 0x00, 0x00])
        elif port == 28:                                  # CAN IL: [id, status, tid16, ...]
            tid = list(msg[2:4]) if len(msg) >= 4 else [0, 0]
            if msg[0] == 0x04:                            # RECV_SIGNAL_ARRAY: nos16 + 6-byte entries (id32, 2)
                nos = msg[4] | msg[5] << 8; ids = [struct.unpack_from('<I', bytes(msg), 6 + 6 * i)[0] for i in range(nos)]
                CANLOG['polled'].update(i & 0xffff for i in ids)
                recs = [b for sid in ids[:5] for b in can_record(sid)]
                send_data(28, [0x84, 0x00] + tid + [len(ids[:5]), 0] + recs)
            elif msg[0] == 0x05:                          # SET_SIGNAL_FILTER -> complete; remember the id
                subscribed.add(struct.unpack_from('<I', bytes(msg), 4)[0]); send_data(28, [0x85, 0x00] + tid)
                if len(msg) >= 6 and msg[0] == 0x05:      # (unused ids pass through to the viewer's list)
                    CANLOG['polled'].add(struct.unpack_from('<I', bytes(msg), 4)[0] & 0xffff)
            elif msg[0] == 0x02:                          # SEND_SIGNAL_ARRAY: the CCPU transmits on CAN
                for cid, data in parse_send_array(msg): can_log('tx', cid, data); ahu_tx(cid, data)
                ahu_answer()
                send_data(28, [0x82, 0x00] + tid)
            elif msg[0] == 0x06:                          # REGISTER_SIGNAL_NOTIFICATION: nos16 + (id32, 2) like 0x04;
                nos = msg[4] | msg[5] << 8                # these ids (faceplate 0x2A0.., LIN 0x002) get pushed too
                subscribed.update(struct.unpack_from('<I', bytes(msg), 6 + 6 * i)[0] for i in range(nos) if 10 + 6 * i <= len(msg))
                send_data(28, [msg[0] | 0x80, 0x00] + tid)
            elif msg[0] == 0x0b:                          # GET_CAPABILITIES (8-bit tid in [3])
                send_data(28, [0x8b, msg[1]] + [0] * 12)
        elif port == 33:                                  # CAN display TP (LBP to the instrument cluster): no cluster here
            cluster_tp(msg)
        elif port == 38 and msg[0] == 0x02 and len(msg) >= 4: # inbound diag GET_OID_DATA_REQUEST: count16, (major16, minor16)*
            if os.path.exists(os.path.join(here, 'out', 'asbuilt_off')): return    # A/B test: behave as before AsBuilt
            n = msg[2] | msg[3] << 8; oids = [struct.unpack_from('<HH', bytes(msg), 4 + 4 * i) for i in range(n)]
            body = []
            exp = None
            try:                                          # mapping experiment (oidmap_build.py): "k [value]"
                ex = open(os.path.join(here, 'out', 'oid_exp')).read().split(); exp = int(ex[0])
                expv = int(ex[1], 16) if len(ex) > 1 else 0xff
            except (OSError, ValueError, IndexError): pass
            if n > 20:
                with open(os.path.join(here, 'out', 'oid_req.txt'), 'w') as f: f.write(' '.join('%d:%d' % o for o in oids))
            for i, (mj, mn) in enumerate(oids):
                v = (expv if (i + 1) >> exp & 1 else 0) if exp is not None and n > 20 else oid_value(mj, mn)
                w = 2 if len(oid_fields().get((mj, mn), ())) > 8 else 1   # 16-bit fields: 2 bytes, little-endian
                body += list(struct.pack('<HHH', mj, mn, w)) + list(v.to_bytes(w, 'little'))
            send_data(38, [0x82, msg[1], 0x00, 0x00, n & 0xff, n >> 8] + body)
            if n > 20: asbuilt_at[0] = time.time()
        elif port == 38 and msg[0] == 0x03:                # SET_OID_DATA_REQUEST -> SET_OID_DATA_RESPONSE ok
            send_data(38, [0x83, msg[1], 0x00, 0x00])
        elif port == 8 and msg[0] == 0x02 and len(msg) >= 4: # CCPU SET_PM_STATE (payload: 00, pm_state, ..) -> complete
            send_data(8, [0x82, msg[1], 0x00, 0x00, 0x00, 0x00])
            print(f'[vmcu] CCPU requests pm_state {msg[3]} ({ {6: "suspend", 7: "off", 8: "reboot"}.get(msg[3], "?") })', flush=True)
            if msg[3] == PM_OFF: schedule(1.0, 'off')            # let the ack go out, then cut power
            elif msg[3] == PM_SUSPEND: schedule(1.0, 'freeze')
            elif msg[3] == PM_REBOOT: schedule(1.0, 'reboot')            # power-cycle: off, then on again
        elif port == 8 and msg[0] < 0x80:                 # power/RTC requests: reply id|0x80 (TID, status 0, ...)
            n = 1 if msg[0] == 0x42 else 4                # 0xC2 SetNmStatusComplete carries 1 byte; 0x83/0x85/... 4
            send_data(8, [msg[0] | 0x80, msg[1]] + [0] * n)
    def oid_value(major, minor):
        """AsBuilt OID (major 0xA0) value from config/asbuilt.json (saved by the web UI) via vmcu_oidmap.json"""
        try:
            fld = oid_fields().get((major, minor))
            if not fld: return 0
            de = asbuilt.de_bytes(asbuilt.load()); v = 0
            try:                                          # bisect mode: out/oid_mix = {"alt": {DE: hex}, "use_alt": [minor..]}
                mix = json.load(open(os.path.join(here, 'out', 'oid_mix')))
                if minor in mix['use_alt']: de = {k: list(bytes.fromhex(h)) for k, h in mix['alt'].items()}
            except (OSError, ValueError, KeyError): pass
            for d, b, bit in fld:
                v = v << 1 | ((de[d][b] >> bit) & 1 if d in de and b < len(de[d]) else 0)
            return v
        except (OSError, ValueError, KeyError) as e:
            print(f'[vmcu] asbuilt: {e}', flush=True); return 0
    def pm(state):
        pm_tid[0] = (pm_tid[0] + 1) & 0xff; send_data(8, [0x02, pm_tid[0], 0x00, state, 0x00, 0x00])
    def wake():
        if P['s'] == 'suspended': monitor('cont'); time.sleep(0.2)
        if P['s'] != 'on': pm(PM_ON); set_power('on'); schedule(None, None)
    # A thread of its own reads the link as soon as the CCPU writes, so QEMU's UART never finds the socket full.
    rxq = queue.Queue()
    def reader():
        while True:
            try: d = s.recv(65536)
            except OSError: d = b''
            rxq.put(d)
            if not d: return
    threading.Thread(target=reader, daemon=True).start()
    heard = link_up                                        # anything from this unit yet?
    while True:
        try: d = rxq.get(timeout=0.1); r = True
        except queue.Empty: r = False
        asleep = P['s'] == 'suspended'                   # QEMU frozen: it reads nothing, so send nothing
        if link_up and grant_at and not asleep and time.time() >= grant_at:    # periodic credit refresh, as the CCPU does
            grant_at = time.time() + 1.0; first = not credit_logged; credit_logged = True
            for port in IPC_PORTS: send([port << 2 | 2, 0x01, 0x00, 0x08], quiet=not first)
        if link_up and subscribed and not asleep and (time.time() - last_can >= 0.5 or AHU.pop('push', False)):   # push live CAN frames (RECV_SIGNAL_ARRAY_INDICATE)
            last_can = time.time(); car_clock(time.time() + rtc['ofs']); ahu_tick()
            known = {i & 0xffff for i in subscribed}       # emulated nodes (AHU/ACU) and web overrides: frames the CCPU only
            sids = sorted({i for i in subscribed if frame(i & 0xffff) is not None} |   # polled once; push them on I-CAN
                          {0x01800000 | c for c in list(OVR) + list(EMU) if c not in known})
            # One record per message (the CCPU takes each record's length from its CAN database, so a wrong length in a
            # batch shifts every later record), but at most 4 messages per cycle: the CCPU's receive window is 8 messages
            # and ~10 a cycle made it drop the link. Changed frames go first, the rest round-robin.
            changed = [i for i in sids if PUSHED.get(i) != frame(i & 0xffff)]
            rest = [i for i in sids if i not in changed]
            if rest: k = PUSHED.get('rr', 0) % len(rest); rest = rest[k:] + rest[:k]; PUSHED['rr'] = k + 4
            for i in (changed + rest)[:4]:
                PUSHED[i] = frame(i & 0xffff)
                send_data(28, [0x0a, 0x00, 0, 0, 1, 0] + can_record(i), quiet=True)
        if link_up and not asleep and time.time() >= rtc['next'] and grant_at:     # VMCU RTC -> VS_Clock (port 8 0x0A)
            # [0A, tid, t32, t32b]: SS_SCM_IPC HandleRtcTimerMessage forwards t32 (unix seconds, UTC) to
            # VS_CLOCK_QUEUE and drops the message when the second word is 0.
            rtc['next'] = time.time() + 60; t = int(time.time() + rtc['ofs'])
            pm_tid[0] = (pm_tid[0] + 1) & 0xff; send_data(8, [0x0a, pm_tid[0]] + list(struct.pack('<II', t, t)), quiet=True)
        setf = os.path.join(here, 'out', 'vmcu_set')      # web UI car / CAN controls: lines "key value"
        if os.path.exists(setf):
            for line in open(setf).read().splitlines():
                k, _, v = line.strip().partition(' ')
                try:
                    if k == 'gear' and v in GEAR: CAR['gear'] = v; car_109()
                    elif k == 'speed': CAR['speed'] = max(0, min(250, float(v))); car_109()
                    elif k == 'clock':                         # 'host' or unix seconds
                        rtc['ofs'] = 0.0 if v == 'host' else float(v) - time.time(); rtc['next'] = 0
                    elif k in ('icp', 'knob'): icp_cmd(k, v)
                    elif k == 'can':                           # "can 3B3 41000000..." | "can 3B3 -" (clear override)
                        cid, _, hx = v.partition(' '); cid = int(cid, 16) & 0x7ff
                        if hx.strip() in ('', '-'): OVR.pop(cid, None)
                        else: OVR[cid] = bytes.fromhex(hx.replace(' ', '')).ljust(8, b'\0')[:8]
                    else: continue
                    print(f'[vmcu] set {k} {v}', flush=True); last_can = 0
                except Exception as e: print(f'[vmcu] bad set {line!r}: {e!r}', flush=True)   # never take the VMCU down
            os.unlink(setf)
        if time.time() - last_state >= 0.5:
            last_state = time.time()
            try:
                with open(lpath + '.tmp', 'w') as f: json.dump({'link': link_up, 'sub': sorted(subscribed), 'txseq': txseq, 'sock': qemu_id()}, f)
                hostipc.replace(lpath + '.tmp', lpath)
            except OSError: pass
            write_can_state({'t': last_state, 'link': link_up, 'last_rx': last_rx, 'asbuilt': asbuilt_at[0], 'power': P['s'], 'rtc': int(time.time() + rtc['ofs']),
                             'subscribed': sorted('%03X' % (i & 0xffff) for i in subscribed if i >> 24 == 1),
                             'polled': sorted('%03X' % i for i in CANLOG['polled']),
                             'radio': {'on': AHU.get('on', False), 'band': TUNER['band'],   # web UI plays the demo track
                                       'name': 'DEMO FM' if TUNER['band'] == 'FM' else 'DEMO DAB'}})
        ignf = os.path.join(here, 'out', 'vmcu_ign')      # runtime ignition change (web UI): off|acc|run|start
        if os.path.exists(ignf):
            v = open(ignf).read().strip(); os.unlink(ignf)
            if v in IGN:
                car_event('ign', v); last_can = 0
                if v != 'off' and P['s'] in ('standby', 'suspended', 'suspending'): wake()
                open(os.path.join(here, 'out', 'vmcu_ign.cur'), 'w').write(v)
        doorf = os.path.join(here, 'out', 'vmcu_door')    # runtime driver-door change (web UI / door.py): open|closed
        if os.path.exists(doorf):
            v = open(doorf).read().strip(); os.unlink(doorf)
            if v in ('open', 'closed'):
                last_can = 0
                if car_event('door', v) and P['s'] == 'on' and link_up:      # accessory delay over -> standby
                    pm(PM_STANDBY); set_power('standby'); schedule(STANDBY_S, 'freeze')
        cmdf = os.path.join(here, 'out', 'vmcu_cmd')      # web UI power buttons: shutdown | suspend | resume
        if os.path.exists(cmdf):
            v = open(cmdf).read().strip(); os.unlink(cmdf)
            if v == 'resume': wake()
            elif v == 'relink':                          # VMCU-initiated link teardown: the CCPU sets the link up again
                send([0x01, 0x00, 0x03, 0x01, 0x02]); link_up = False; txseq.clear(); startup.clear()
            elif v == 'suspend' and P['s'] in ('on', 'standby') and link_up:
                if P['s'] == 'on': pm(PM_STANDBY)
                set_power('suspending'); schedule(1.5, 'freeze')
            elif v == 'shutdown' and P['s'] == 'suspended': monitor('cont'); set_power('off'); monitor('quit'); break
            elif v == 'shutdown' and P['s'] != 'shutting_down' and link_up:
                pm(PM_SUSPEND); set_power('shutting_down'); schedule(SHUTDOWN_FALLBACK_S, 'off')
        if os.path.exists(os.path.join(here, 'out', 'vmcu_wake')):          # unlock (older web UI)
            os.unlink(os.path.join(here, 'out', 'vmcu_wake')); wake()
        if P['s'] == 'shutting_down' and P['then'] == 'off' and time.time() - max(last_rx, P['at'] - SHUTDOWN_FALLBACK_S) > 45:
            P['at'] = time.time()            # silent for 45 s: the unit has shut down (its last PM message was lost)
        if P['at'] and time.time() >= P['at']:
            then = P['then']; schedule(None, None)
            if then == 'off': set_power('off'); monitor('quit'); break
            if then == 'reboot': set_power('off'); monitor('quit'); restart_later(); break
            if then == 'freeze': monitor('stop'); set_power('suspended')   # SoC asleep, RAM kept
        if P['s'] == 'suspended': continue                 # no heartbeat/credit/CAN traffic while asleep
        inj = os.path.join(here, 'out', 'vmcu_inject')     # runtime injection: lines "PORT HEXBYTES" (data msgs)
        if link_up and os.path.exists(inj):
            for line in open(inj).read().splitlines():
                if line.strip() and not line.startswith('#'):
                    pt, hx = line.split(None, 1); print(f'[vmcu] inject port {pt}: {hx}', flush=True)
                    send_data(int(pt, 0), bytes.fromhex(hx))
            os.unlink(inj)
        if link_up and time.time() - last_wd >= 1.0:       # VMCU heartbeat on port 4: the CCPU tears the link
            last_wd = time.time(); send_data(4, [0x01, 0x00], quiet=True)  # down after 3000 ms without one (port cfg)
        if not r: continue
        while d and not rxq.empty():                      # and whatever else came meanwhile
            more = rxq.get_nowait()
            if not more: rxq.put(more); break             # end of the link: handled after this batch
            d += more
        if not d:
            if heard: break
            s = connect(); t0 = time.time()                # run.py starts a QEMU again whose unit did not begin to boot
            threading.Thread(target=reader, daemon=True).start(); continue
        heard = True
        for fr, p in deframer.feed(d):
            key = p[:3] + p[4:-2]
            seen[key] = seen.get(key, 0) + 1
            if seen[key] <= 3 and not (p[0] & 3 == 2 and p[1] & 1): print(f'[vmcu] {time.time()-t0:7.2f} rx {p.hex(" ")} ok', flush=True)
            if a.echo: s.sendall(b'\0' + fr + b'\0'); continue
            last_rx = time.time()
            p = p[:-2]
            kind, port = p[0] & 3, p[0] >> 2
            if kind == 2:                                     # credit / ack from CCPU
                # Odd sequence bytes are credit grants. Only a numbered ACK 0
                # with room for all three packets can request startup replay.
                if startup and port == 8 and len(p) == 4 and p[1] % 2 == 0:
                    if p[1]:
                        startup.clear()
                    elif (link_up and P['s'] == 'on' and txseq.get(8) == 3
                          and len(startup) == 3 and p[2] == 0 and p[3] >= 3):
                        print('[vmcu] the unit missed the first power messages: sending them again', flush=True)
                        for packet in startup:
                            send(packet)                      # preserve sequence numbers and transaction IDs
                        startup.clear()
                continue
            if kind == 0:                                     # data frame: ack it, then hand to the app layer
                sq = p[1] >> 1
                # ack + credit. The credit field is an absolute RX window, not "bytes consumed": answering with the frame
                # length shrank the CCPU's window to one message, so it sent ~1 msg/s (after each periodic credit) and
                # its TX table filled up with CAN IL requests (243 entries -> low-priority sends such as the AsBuilt
                # GET_OID_DATA_REQUEST failed with rc 1).
                send([port << 2 | 2, ((sq + 1) & 0x7f) << 1, 0x00, 0x08])
                try: on_data(port, p[2:])
                except (IndexError, struct.error) as e:       # cut short: one bad message must not end the link
                    print(f'[vmcu] bad message on port {port}: {p.hex(" ")} ({e})', flush=True)
                continue
            ch, typ, seq = kind, p[2], p[3]
            # link control is port 0 only (p[0] == 0x01); port 4 also sends kind-1 type-1 frames (11 00 01 xx, every
            # 10 s) that are not link setup and must not reset the link
            if ch == 1 and port == 0 and typ == 0x03:         # Link Teardown: start over
                link_up = False; txseq.clear(); startup.clear(); print('[vmcu] link teardown, reason', p[4], flush=True)
                # keep `subscribed`: VS_CANShadow sets its ~150 filters once at boot (an early teardown came halfway through and
                # dropped every ACU/AHU frame) and does not repeat them after the link comes back
                # Link Tear Down Complete [01, 00, 83, counter] (SS_SCM_IPC SendLinkTeardownComplete 0x10d964 builds
                # the same frame for the other direction).
                send([0x01, 0x00, 0x83, seq])
                continue
            if ch == 1 and port == 0 and typ == 0x01:         # Link Setup Request -> Link Setup Response
                # Answer every request, also while the link is up: after a teardown (e.g. a guest stall > 3 s trips
                # a port timer) the CCPU sends Setup Requests with an increasing counter (byte 3) and gives up for
                # good (SS_SCM_IPC exits, link silent until reboot) if the retries go unanswered.
                if link_up: print(f'[vmcu] link setup request {seq} while up: re-handshake', flush=True)
                deframer.parts.clear(); startup.clear()    # nothing from before the setup is continued
                txseq.clear()                              # (filters kept, see teardown; start.sh starts a fresh VMCU per boot)
                # bytes 4..9 echo the request: 6..9 is the CCPU's link signature (f3 12 3a 21), checked
                # against its own (SS_SCM_IPC 0x10e5f4); zeros -> "Incorrect signature" and the CCPU retries setup
                body = list(p[4:10]) + [0] * (6 - len(p[4:10]))
                send([0x01, 0x00, 0x81, seq] + body)
                send([0x01, 0x00, 0x02, seq] + body)   # Link Setup Complete
                link_up = True
                # Grant TX credit on every CCPU port (table at SS_SCM_IPC 0x1289bc). A port with queued data
                # and no credit trips the CCPU's flow-control timer (~3 s) -> Link Teardown reason 2.
                grant_at = time.time() + 0.5                   # credits sent with Setup Complete get reset

if __name__ == '__main__': main()
