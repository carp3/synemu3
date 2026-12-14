# Windows IPC timing, power-on and retained boot

**Result.** One guest CPU with fixed instruction pacing let the IPC worker keep up and SYNC reach its menus on this Windows machine. Power-off and retained restart worked. Menu response is still slow and link resets still occur. The workaround is opt-in.

> **Since v0.3** the causes found for these stalls are fixed in every mode: the emulated Wi-Fi no longer freezes the
> unit on Windows, interrupted messages on the link are joined (`Deframer` in `vmcu.py`), and the retry described below
> works without this option. The launcher waits for the unit's own signals instead of the fixed settling times in the
> table. Paced mode stays available for very slow PCs; this page describes it as measured on `77d4396`.

## Reproduce on Windows

Base `77d4396`. The test machine used an Intel Core i7-920, GeForce GTX 1080 and SYNC 3.4.26057. Use an isolated Windows package built from this branch with your own supported firmware. Keep the original installation and disk chain separate. Run one instance at a time.

In Command Prompt in the package directory, with no existing CPU or timeout overrides, run

```bat
set SYNEMU_WINDOWS_PACED=1
set SYNEMU_AUDIO=none
set SYNEMU_MIC=0
sync3-start.bat
```

For a new unit pass the local firmware package as the first argument. For a retained unit start with its saved disk. Use browser shutdown or Ctrl+C in the same window. If using the separate stop script, set the same pacing option in that shell. Clear it with `set SYNEMU_WINDOWS_PACED=` to restore the standard launch defaults.

| Setting | Standard | Paced Windows |
|---|---|---|
| QEMU | `-smp 2 -accel tcg,thread=multi` | `-smp 1 -accel tcg,thread=single -icount shift=3,sleep=on` |
| First boot settling once the unit is ready | 90 s | 360 s |
| VMCU shutdown fallback | 300 s | 1,200 s |
| Launcher stop timeout | 300 s | 1,230 s |

Machine and CPU stay at `-M omap5-uevm -m 2048 -cpu cortex-a15,cntfrq=6144000,has_el3=off,has_el2=off`. Explicit `--smp`, `SYNC3_SMP`, `FIRSTBOOT_SETTLE` and `STOP_TIMEOUT` overrides still apply. The additional 30 seconds allow for QEMU exit. The existing 45-second silence rule remains in place.

## Confirmed findings

For the scheduling comparison, keep single-thread TCG and shift 3 fixed. Change only `-smp`. QNX procfs and TraceEvent samples identified the priority-60 round-robin SS_SCM_IPC channel 4 worker serving a 2 ms timer.

| Measure | Two vCPUs | One vCPU |
|---|---:|---:|
| Receive exits per guest second | ~351 | 500 |
| Queued pulses, first → last | 645 → 6,552 | 0 → 0 |
| Worker state in 35 samples | 29 ready, 6 running | 34 receive-blocked, 1 ready |

The two-CPU worker was runnable and falling behind. One CPU restored the expected service rate. This comparison does not isolate the effect of switching away from multi-threaded TCG.

Port 4 heartbeats and port 8 power management have independent sequence counters. In a black-screen boot the host sent RTC 0, reply 1 and power request 2. The guest still expected 0 with credit 4. The host had advanced on send and marked the power request sent. Generic grants never acknowledged the missing packet. Heartbeat progress therefore cannot prove power-on.

## Live-tested changes

These results come from isolated Windows runs with equivalent QEMU arguments and a tracing version of the helper. The final environment switch, launcher integration and timeout margin were checked offline. The complete branch has not been booted.

* Without the observer, a 300 s fallback interrupted shutdown. With 360 s settling and a 1,200 s fallback, guest PM_OFF arrived after 615.203 s on first boot and 563.406 s on retained restart. Both stopped images passed `qemu-img check`.
* On the normal path with the revised helper, the first setup request preceded RTC by 328 ms, ACK 1 by 391 ms, the single power request by 406 ms, ACK 3 by 484 ms and transaction 1 completion by 609 ms. The HMI became visible without intervention. No retry fired.
* After setup dismissal and navigation to Settings, browser shutdown produced PM_OFF after 746.485 s. Restart opened Settings without setup. Individual preference values were not checked.
* The first revised run recorded 602 valid heartbeat ACK frames for 603 sends, with two reason-2 teardowns and renewed setup. A longer retained run recorded 12,069 ACK frames for 12,075 sends and zero teardowns. Another shift-3 restart had a teardown and recovered. Counts include duplicates.

## Offline-only correction and checks

In paced mode, cache only the initial port 8 RTC, reply and power-on request. If a valid numbered ACK 0 still expects the RTC and grants space for all three, replay them once with the same sequence and transaction IDs. Discard the cache on progress, link reset or later port 8 traffic.

Replaying the captured failure with duplicate ACK 0 produced one byte-identical retry. A receiver model dropping the first RTC advanced from next-expected 0 to 3. The next fresh send used 3. Credit-only, insufficient-credit, malformed, bad-checksum, wrong-port and stale ACKs did not trigger replay. Successful startup traffic was unchanged over the first 500 ms. With pacing disabled, both replay streams matched upstream.

Live recovery still requires a real ACK 0 followed by progress to 3, transaction 1 completion and no duplicate application action.

## Responsiveness and open questions

Use the browser touch endpoint for a roughly 120 ms press. Record the first changed shared-frame sequence and the last change before two seconds of quiet. Each row is one transition, measured in host seconds from press-down. Dismiss any modal warning before timing a background button.

| Target | HTTP down | First change | Last change |
|---|---:|---:|---:|
| Home | 12 ms | 3.634 s | 6.589 s |
| Settings | 7 ms | 0.331 s | 9.874 s |
| Audio | 7 ms | 2.473 s | 10.568 s |

* Two idle guest sleeps of 2 s took 6.51 and 6.71 host seconds. The interval overlapping Audio → Settings took 12.65 s including scheduling and serial overhead. Between first and last changes, 171 frame increments over 10.46 s averaged 16.4/s. The browser counter measures painted frames. Separately reported rates of about 10 fps on Windows and over 60 on Mac used different hardware and workloads.
* The same menu interval consumed 10.8 QEMU CPU seconds and 1.84 renderer CPU seconds. ACKs continued through stalls. Guest execution and timers lagged before browser display. Synchronous graphics waits have not been ruled out.
* **Rejected shift 4.** The nominal 10 s guest IPC interval shortened from a median 34.6 to about 25 host seconds in the sampled windows. Session lengths differed. Four reason-2 teardown messages occurred in two pairs. Both touch events reached the guest within 395 ms but Audio showed no frame change for 35 s after tapping Settings.
* The cause of initial RTC nonacceptance, fragmented port 38 requests and port 4 credit stalls remains open. This change does not implement general retransmission or reassembly. Audio output was disabled.
