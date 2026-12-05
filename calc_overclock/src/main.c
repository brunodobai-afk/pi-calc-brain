/*
 * PIBOC v1.0 - TI-83 Premium CE / TI-84 Plus CE Hardware Overclock & Bench
 *
 * Honest hardware controls built on real eZ80 / PL111 registers:
 *   1) Flash Wait States (0xE00305): 4 (TI-OS) -> 3 (CEdev) -> 2 (Fast) -> 1 (Max)
 *      with Flash CRC safety check + real 48 MHz TIMER2 KB/s verification
 *   2) PL111 LCD Porch Clock Overclock: Bus-Boost (~48Hz) .. Ultra/Max (~90-103Hz)
 *      with automatic 4-second [ENTER] keep guard (auto-reverts if unstable)
 *   3) USB Link Scheduler Profile (ASST=0 Zero-Sleep + 1024B Burst RX) saved in
 *      AppVar PIBOCFG for PIBRAIN.8xp (Note: FOTG210 USB PHY stays 12 Mbps Full-Speed)
 *
 * NOTE: Uses hardware Timer 2 ONLY so CEdev C runtime Timer 1 (clock/delay) is
 * never disturbed, and every wait loop polls [ON] + hardware timeout bounds.
 */

#include <fileioc.h>
#include <graphx.h>
#include <keypadc.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>
#include <sys/lcd.h>
#include <sys/timers.h>
#include <tice.h>

#define FLASH_WS_REG   (*(volatile uint8_t *)0xE00305)
#define CFG_VAR_NAME   "PIBOCFG"
#define CFG_MAGIC      "PBOC"
#define CFG_VERSION    1

typedef struct __attribute__((packed)) {
    uint32_t pad0 : 2;
    uint32_t PPL  : 6;
    uint32_t HSW  : 8;
    uint32_t HFP  : 8;
    uint32_t HBP  : 8;

    uint32_t LPP  : 10;
    uint32_t VSW  : 6;
    uint32_t VFP  : 8;
    uint32_t VBP  : 8;

    uint32_t PCD_LO : 5;
    uint32_t CLKSEL : 1;
    uint32_t ACB    : 5;
    uint32_t IVS    : 1;
    uint32_t IHS    : 1;
    uint32_t IPC    : 1;
    uint32_t IOE    : 1;
    uint32_t pad1   : 1;
    uint32_t CPL    : 10;
    uint32_t BCD    : 1;
    uint32_t PCD_HI : 5;
} pl111_timing_t;

_Static_assert(sizeof(pl111_timing_t) == 12, "pl111_timing_t must be 12 bytes");

typedef struct __attribute__((packed)) {
    char     magic[4];
    uint8_t  version;
    uint8_t  wait_states; /* 1..4 */
    uint8_t  lcd_preset;  /* 0..4 */
    uint8_t  usb_mode;    /* 0..1 */
} pb_oc_cfg_t;

typedef struct {
    uint32_t flash_kbps;
    uint32_t ram_kbps;
    uint32_t alu_kops;
    uint16_t lcd_dhz;     /* tenths of Hz, e.g. 657 = 65.7 Hz */
    uint32_t flash_crc;
    bool     valid;
} bench_res_t;

#define COL_BG      0x04
#define COL_HDR     0x08
#define COL_CARD    0x24
#define COL_SEL     0x2C
#define COL_BORDER  0x30
#define COL_GREEN   0x38
#define COL_BRIGHT  0xBF
#define COL_WHITE   0xFF
#define COL_GRAY    0xB6
#define COL_YELLOW  0xFC
#define COL_RED     0xE0

static pl111_timing_t orig_timing;
static uint8_t orig_wait_states = 3;
static pb_oc_cfg_t cfg;
static bench_res_t base_bench;
static bench_res_t cur_bench;
static uint32_t ref_flash_crc = 0;
static char status_msg[40] = "Ready. Choose row & press [ENTER]!";
static uint8_t cursor = 0;

/* Hardware Timer 2 helpers (48 MHz CPU clock; never touches CEdev Timer 1) */
static void tmr2_start(void) {
    timer_Disable(2);
    timer_Set(2, 0);
    timer_Enable(2, TIMER_CPU, TIMER_NOINT, TIMER_UP);
}

static uint32_t tmr2_read(void) {
    return timer_GetSafe(2, TIMER_UP);
}

static void tmr2_stop(void) {
    timer_Disable(2);
}

/* Interruptible idle delay using Timer 2; returns true immediately if [ON] pressed */
static bool safe_idle_ms(uint16_t ms) {
    uint32_t target = (uint32_t)ms * 48000UL;
    uint32_t max_spins = (uint32_t)ms * 25000UL + 50000UL;
    tmr2_start();
    for (uint32_t spin = 0; spin < max_spins; spin++) {
        if (kb_On) {
            tmr2_stop();
            return true;
        }
        if (tmr2_read() >= target) {
            break;
        }
    }
    tmr2_stop();
    return kb_On;
}

static void init_palette(void) {
    uint16_t pal[256];
    for (uint16_t i = 0; i < 256; i++) {
        uint8_t r3 = (i >> 5) & 0x07;
        uint8_t g3 = (i >> 2) & 0x07;
        uint8_t b2 = i & 0x03;
        uint8_t r8 = (uint8_t)((r3 * 255U) / 7U);
        uint8_t g8 = (uint8_t)((g3 * 255U) / 7U);
        uint8_t b8 = (uint8_t)((b2 * 255U) / 3U);
        pal[i] = gfx_RGBTo1555(r8, g8, b8);
    }
    /* Crisp Matrix-Obsidian accent overrides in low slots */
    pal[COL_BG]     = gfx_RGBTo1555(5, 10, 8);
    pal[COL_HDR]    = gfx_RGBTo1555(8, 22, 15);
    pal[COL_CARD]   = gfx_RGBTo1555(11, 25, 19);
    pal[COL_SEL]    = gfx_RGBTo1555(18, 66, 43);
    pal[COL_BORDER] = gfx_RGBTo1555(30, 110, 72);
    pal[COL_GREEN]  = gfx_RGBTo1555(46, 229, 139);
    pal[COL_BRIGHT] = gfx_RGBTo1555(176, 255, 212);
    gfx_SetPalette(pal, sizeof(pal), 0);
}

static void gc_before_cb(void) {
    gfx_End();
}

static void gc_after_cb(void) {
    gfx_Begin();
    gfx_SetDrawBuffer();
    init_palette();
}

static uint32_t flash_scan_crc(uint24_t len) {
    const volatile uint8_t *rom = (const volatile uint8_t *)0x020000;
    uint32_t crc = 0x811C9DC5UL;
    for (uint24_t i = 0; i < len; i++) {
        crc ^= rom[i];
        crc = (crc << 5) ^ (crc >> 27) ^ (crc + 0x9E37U);
    }
    return crc;
}

static uint16_t measure_lcd_dhz(void) {
    /* Sync cleanly to PL111 Vcomp (bit 3 = 0x08 in lcd_IntStatus) using Timer 2,
     * with hard 200ms per-VSYNC timeout + immediate [ON] exit so nothing can hang.
     */
    const uint32_t vsync_timeout = 9600000UL; /* 200 ms @ 48 MHz */

    tmr2_start();
    lcd_IntAcknowledge = 0x08;
    while (!(lcd_IntStatus & 0x08)) {
        if (kb_On || tmr2_read() >= vsync_timeout) {
            tmr2_stop();
            return 0;
        }
    }
    lcd_IntAcknowledge = 0x08;

    tmr2_start();
    for (uint8_t f = 0; f < 4; f++) {
        while (!(lcd_IntStatus & 0x08)) {
            if (kb_On || tmr2_read() >= vsync_timeout) {
                tmr2_stop();
                return 0;
            }
        }
        lcd_IntAcknowledge = 0x08;
    }
    uint32_t ticks = tmr2_read();
    tmr2_stop();

    if (ticks < 100000UL) return 0;
    uint32_t dhz = (uint32_t)((48000000ULL * 40ULL) / ticks);
    if (dhz > 9999UL) dhz = 9999UL;
    return (uint16_t)dhz;
}

static bench_res_t run_benchmark(void) {
    static uint8_t ram_src[2048];
    static uint8_t ram_dst[2048];
    bench_res_t r;
    memset(&r, 0, sizeof(r));

    for (uint16_t i = 0; i < sizeof(ram_src); i++) {
        ram_src[i] = (uint8_t)(i ^ 0x5A);
    }

    if (kb_On) return r;

    /* 1. Flash Sequential Read (16 KB @ 0x020000) */
    tmr2_start();
    r.flash_crc = flash_scan_crc(16384UL);
    uint32_t f_ticks = tmr2_read();
    tmr2_stop();
    if (f_ticks > 0) {
        r.flash_kbps = (uint32_t)((16ULL * 48000000ULL) / f_ticks);
    }

    if (kb_On) return r;

    /* 2. SRAM Copy Bandwidth (64 * 2 KB = 128 KB) */
    tmr2_start();
    volatile uint8_t sink = 0;
    for (uint8_t k = 0; k < 64; k++) {
        memcpy(ram_dst, ram_src, sizeof(ram_dst));
        sink ^= ram_dst[(uint16_t)k * 17U];
    }
    (void)sink;
    uint32_t r_ticks = tmr2_read();
    tmr2_stop();
    if (r_ticks > 0) {
        r.ram_kbps = (uint32_t)((128ULL * 48000000ULL) / r_ticks);
    }

    if (kb_On) return r;

    /* 3. eZ80 ALU Integer Loop (20,000 MAC ops) */
    tmr2_start();
    volatile uint24_t acc = 1;
    for (uint16_t it = 0; it < 20000U; it++) {
        acc = (acc * 33U) + it + 7U;
    }
    (void)acc;
    uint32_t a_ticks = tmr2_read();
    tmr2_stop();
    if (a_ticks > 0) {
        r.alu_kops = (uint32_t)((20000ULL * 48000ULL) / a_ticks);
    }

    if (kb_On) return r;

    /* 4. Real VSYNC LCD Refresh Rate */
    r.lcd_dhz = measure_lcd_dhz();
    r.valid = true;
    return r;
}

static void restore_lcd_factory(void) {
    memcpy((void *)&lcd_Timing0, &orig_timing, sizeof(orig_timing));
}

static void apply_lcd_preset(uint8_t preset) {
    restore_lcd_factory();
    pl111_timing_t t = orig_timing;

    if (preset == 0) {
        /* Bus Boost (~48 Hz): extra vertical porch cuts DMA memory bus load */
        uint16_t vfp = (uint16_t)t.VFP + 80U;
        t.VFP = (vfp > 250U) ? 250U : (uint8_t)vfp;
        memcpy((void *)&lcd_Timing0, &t, sizeof(t));
    } else if (preset == 2) {
        /* OC Fast (~75 Hz): trim horizontal/vertical porches safely */
        t.HFP = 55;
        t.HBP = 45;
        t.VFP = 135;
        memcpy((void *)&lcd_Timing0, &t, sizeof(t));
    } else if (preset == 3) {
        /* OC Ultra (~89 Hz*): tighter porches */
        t.HFP = 40;
        t.HBP = 30;
        t.VFP = 100;
        memcpy((void *)&lcd_Timing0, &t, sizeof(t));
    } else if (preset >= 4) {
        /* OC Max (~103 Hz*): minimal safe RGB porches */
        t.HFP = 28;
        t.HBP = 20;
        t.VFP = 70;
        memcpy((void *)&lcd_Timing0, &t, sizeof(t));
    }
}

static bool apply_wait_states_safe(uint8_t ws) {
    if (ws < 1) ws = 1;
    if (ws > 4) ws = 4;
    FLASH_WS_REG = ws;
    uint32_t chk = flash_scan_crc(16384UL);
    if (chk != ref_flash_crc) {
        FLASH_WS_REG = 3;
        return false;
    }
    return true;
}

static void load_cfg(void) {
    memset(&cfg, 0, sizeof(cfg));
    memcpy(cfg.magic, CFG_MAGIC, 4);
    cfg.version = CFG_VERSION;
    cfg.wait_states = 3;
    cfg.lcd_preset = 1;
    cfg.usb_mode = 1;

    uint8_t h = ti_Open(CFG_VAR_NAME, "r");
    if (h) {
        pb_oc_cfg_t tmp;
        if (ti_Read(&tmp, sizeof(tmp), 1, h) == 1 &&
            memcmp(tmp.magic, CFG_MAGIC, 4) == 0 &&
            tmp.version == CFG_VERSION) {
            if (tmp.wait_states >= 1 && tmp.wait_states <= 4) cfg.wait_states = tmp.wait_states;
            if (tmp.lcd_preset <= 4) cfg.lcd_preset = tmp.lcd_preset;
            if (tmp.usb_mode <= 1) cfg.usb_mode = tmp.usb_mode;
        }
        ti_Close(h);
    }
}

static bool save_cfg(void) {
    ti_SetGCBehavior(gc_before_cb, gc_after_cb);
    uint8_t h = ti_Open(CFG_VAR_NAME, "w");
    if (!h) return false;
    size_t written = ti_Write(&cfg, sizeof(cfg), 1, h);
    if (written == 1 && ti_ArchiveHasRoomVar(h)) {
        ti_SetArchiveStatus(true, h);
    }
    ti_Close(h);
    return written == 1;
}

static const char *lcd_preset_label(uint8_t p) {
    switch (p) {
        case 0: return "BusBoost ~48Hz";
        case 1: return "Stock 60-65Hz";
        case 2: return "OC Fast ~75Hz";
        case 3: return "OC Ultra ~89Hz*";
        case 4: return "OC Max ~103Hz*";
        default: return "Stock";
    }
}

/* Never let gfx_SwapDraw() hang if a display timing stopped PL111 LNBU */
static void safe_swap_draw(void) {
    const uint32_t lnbu_timeout = 3840000UL; /* 80 ms @ 48 MHz */
    if (!(lcd_IntStatus & 0x04)) {
        tmr2_start();
        while (!(lcd_IntStatus & 0x04)) {
            if (kb_On) {
                tmr2_stop();
                return;
            }
            if (tmr2_read() >= lnbu_timeout) {
                tmr2_stop();
                restore_lcd_factory();
                break;
            }
        }
        tmr2_stop();
    }
    if (lcd_IntStatus & 0x04) {
        gfx_SwapDraw();
    }
}

static void draw_ui(void) {
    const system_info_t *si = os_GetSystemInfo();
    char buf[44];

    gfx_FillScreen(COL_BG);
    /* Header */
    gfx_SetColor(COL_HDR);
    gfx_FillRectangle_NoClip(0, 0, 320, 22);
    gfx_SetColor(COL_GREEN);
    gfx_HorizLine_NoClip(0, 22, 320);

    gfx_SetTextBGColor(COL_HDR);
    gfx_SetTextFGColor(COL_BRIGHT);
    gfx_PrintStringXY("PIBos TI-83 OVERCLOCK", 8, 7);
    snprintf(buf, sizeof(buf), "HW:%u WS:%u", (unsigned)si->hardwareVersion, (unsigned)FLASH_WS_REG);
    gfx_SetTextFGColor(COL_GREEN);
    gfx_PrintStringXY(buf, 232, 7);

    /* Hardware Limits Banner (honest facts <= 36 chars per line) */
    gfx_SetColor(COL_CARD);
    gfx_FillRectangle_NoClip(6, 26, 308, 34);
    gfx_SetColor(COL_BORDER);
    gfx_Rectangle_NoClip(6, 26, 308, 34);
    gfx_SetTextBGColor(COL_CARD);
    gfx_SetTextFGColor(COL_WHITE);
    gfx_PrintStringXY("eZ80:48MHz(Max) | USB:12Mbps Full", 12, 31);
    gfx_SetTextFGColor(COL_GRAY);
    gfx_PrintStringXY("Tune: Flash WS, LCD Hz/DMA, USB", 12, 45);

    /* 3 Interactive Knobs (<= 36 chars per line) */
    const char *ws_labels[5] = { "", "1 Extreme*", "2 Fast OC", "3 CEdev", "4 TI-OS" };
    const char *usb_labels[2] = { "Stock ASST1/512B", "Turbo ASST0/1024B" };
    for (uint8_t row = 0; row < 3; row++) {
        uint8_t y = 66 + row * 26;
        bool is_sel = (cursor == row);
        gfx_SetColor(is_sel ? COL_SEL : COL_CARD);
        gfx_FillRectangle_NoClip(6, y, 308, 22);
        gfx_SetColor(is_sel ? COL_BRIGHT : COL_BORDER);
        gfx_Rectangle_NoClip(6, y, 308, 22);
        gfx_SetTextBGColor(is_sel ? COL_SEL : COL_CARD);
        gfx_SetTextFGColor(COL_WHITE);

        if (row == 0) {
            snprintf(buf, sizeof(buf), "%s Flash Wait: <%s>", is_sel ? ">" : " ", ws_labels[cfg.wait_states]);
        } else if (row == 1) {
            snprintf(buf, sizeof(buf), "%s LCD Clock : <%s>", is_sel ? ">" : " ", lcd_preset_label(cfg.lcd_preset));
        } else {
            snprintf(buf, sizeof(buf), "%s USB Pipe  : <%s>", is_sel ? ">" : " ", usb_labels[cfg.usb_mode]);
        }
        gfx_PrintStringXY(buf, 10, y + 7);
    }

    /* Live Hardware Telemetry & Benchmark Card */
    gfx_SetColor(COL_CARD);
    gfx_FillRectangle_NoClip(6, 147, 308, 66);
    gfx_SetColor(COL_BORDER);
    gfx_Rectangle_NoClip(6, 147, 308, 66);
    gfx_SetTextBGColor(COL_CARD);

    gfx_SetTextFGColor(COL_BRIGHT);
    gfx_PrintStringXY("48MHz TIMER2 BENCHMARK", 12, 152);
    if (cur_bench.valid) {
        gfx_SetTextFGColor(COL_WHITE);
        snprintf(buf, sizeof(buf), "Flash:%lu KB/s (Base %lu)",
                 (unsigned long)cur_bench.flash_kbps, (unsigned long)base_bench.flash_kbps);
        gfx_PrintStringXY(buf, 12, 166);
        snprintf(buf, sizeof(buf), "SRAM:%lu KB/s ALU:%lu Kops",
                 (unsigned long)cur_bench.ram_kbps, (unsigned long)cur_bench.alu_kops);
        gfx_PrintStringXY(buf, 12, 180);
        gfx_SetTextFGColor(COL_GREEN);
        snprintf(buf, sizeof(buf), "LCD VSYNC: %u.%uHz (Base %u.%u)",
                 (unsigned)(cur_bench.lcd_dhz / 10), (unsigned)(cur_bench.lcd_dhz % 10),
                 (unsigned)(base_bench.lcd_dhz / 10), (unsigned)(base_bench.lcd_dhz % 10));
        gfx_PrintStringXY(buf, 12, 194);
    } else {
        gfx_SetTextFGColor(COL_YELLOW);
        gfx_PrintStringXY("Measuring...", 12, 174);
    }

    /* Footer */
    gfx_SetColor(COL_HDR);
    gfx_FillRectangle_NoClip(0, 217, 320, 23);
    gfx_SetColor(COL_BORDER);
    gfx_HorizLine_NoClip(0, 217, 320);
    gfx_SetTextBGColor(COL_HDR);
    gfx_SetTextFGColor(COL_YELLOW);
    gfx_PrintStringXY(status_msg, 6, 220);
    gfx_SetTextFGColor(COL_GRAY);
    gfx_PrintStringXY("[ENT]Set [Y=]Bnc [2nd]Sav [CLR/ON]Exit", 6, 230);
    safe_swap_draw();
}

static bool confirm_keep_timing(void) {
    snprintf(status_msg, sizeof(status_msg), "KEEP LCD TIMING? [ENTER]=YES (4s!)");
    draw_ui();
    bool saw_release = false;
    tmr2_start();
    /* Wait up to 4 seconds (48,000,000 * 4 ticks) for a fresh [ENTER] press */
    while (tmr2_read() < 192000000UL) {
        if (kb_On) {
            tmr2_stop();
            return false;
        }
        kb_Scan();
        bool ent_down = (kb_Data[6] & kb_Enter) != 0;
        if (!ent_down) {
            saw_release = true;
        } else if (saw_release) {
            tmr2_stop();
            return true;
        }
        if ((kb_Data[6] & kb_Clear) || kb_On) {
            break;
        }
    }
    tmr2_stop();
    return false;
}

int main(void) {
    kb_DisableOnLatch();
    kb_ClearOnLatch();

    orig_wait_states = FLASH_WS_REG;
    load_cfg();

    gfx_Begin();
    gfx_SetDrawBuffer();
    init_palette();
    /* Snapshot GraphX active 8bpp timing AFTER gfx_Begin() swaps TI-OS timing */
    memcpy(&orig_timing, (const void *)&lcd_Timing0, sizeof(orig_timing));

    /* Draw initial UI FIRST so the screen responds immediately */
    draw_ui();

    ref_flash_crc = flash_scan_crc(16384UL);
    if (!kb_On) {
        base_bench = run_benchmark();
        cur_bench = base_bench;
        draw_ui();
    }

    uint8_t prev_up = 0, prev_dn = 0, prev_lt = 0, prev_rt = 0;
    uint8_t prev_ent = 0, prev_y = 0, prev_2nd = 0, prev_del = 0;

    while (!kb_On) {
        kb_Scan();
        uint8_t k7 = kb_Data[7];
        uint8_t k6 = kb_Data[6];
        uint8_t k1 = kb_Data[1];

        bool dirty = false;
        uint8_t up = k7 & kb_Up;
        uint8_t dn = k7 & kb_Down;
        uint8_t lt = k7 & kb_Left;
        uint8_t rt = k7 & kb_Right;
        uint8_t ent = k6 & kb_Enter;
        uint8_t clr = k6 & kb_Clear;
        uint8_t yeq = k1 & kb_Yequ;
        uint8_t k2nd = k1 & kb_2nd;
        uint8_t del = k1 & kb_Del;

        if (clr) break;

        if (up && !prev_up) {
            cursor = (cursor == 0) ? 2 : (cursor - 1);
            dirty = true;
        }
        if (dn && !prev_dn) {
            cursor = (cursor + 1) % 3;
            dirty = true;
        }
        if (lt && !prev_lt) {
            if (cursor == 0) {
                cfg.wait_states = (cfg.wait_states <= 1) ? 4 : (cfg.wait_states - 1);
            } else if (cursor == 1) {
                cfg.lcd_preset = (cfg.lcd_preset == 0) ? 4 : (cfg.lcd_preset - 1);
            } else {
                cfg.usb_mode ^= 1;
            }
            dirty = true;
        }
        if (rt && !prev_rt) {
            if (cursor == 0) {
                cfg.wait_states = (cfg.wait_states >= 4) ? 1 : (cfg.wait_states + 1);
            } else if (cursor == 1) {
                cfg.lcd_preset = (cfg.lcd_preset + 1) % 5;
            } else {
                cfg.usb_mode ^= 1;
            }
            dirty = true;
        }
        if (ent && !prev_ent) {
            bool ws_ok = apply_wait_states_safe(cfg.wait_states);
            bool reverted = false;
            if (!ws_ok) {
                cfg.wait_states = 3;
                snprintf(status_msg, sizeof(status_msg), "Flash CRC ERR at WS! Reverted to 3.");
            } else {
                apply_lcd_preset(cfg.lcd_preset);
                if (cfg.lcd_preset >= 3) {
                    if (!confirm_keep_timing()) {
                        cfg.lcd_preset = 1;
                        restore_lcd_factory();
                        reverted = true;
                        snprintf(status_msg, sizeof(status_msg), "Reverted to Stock LCD timing.");
                    }
                }
                if (!reverted) {
                    snprintf(status_msg, sizeof(status_msg), "Applied! Benchmarking...");
                    draw_ui();
                }
            }
            cur_bench = run_benchmark();
            if (ws_ok && !reverted) {
                snprintf(status_msg, sizeof(status_msg), "Applied! %luKB/s | %u.%uHz",
                         (unsigned long)cur_bench.flash_kbps,
                         (unsigned)(cur_bench.lcd_dhz / 10), (unsigned)(cur_bench.lcd_dhz % 10));
            }
            dirty = true;
        }
        if (yeq && !prev_y) {
            snprintf(status_msg, sizeof(status_msg), "Running 48MHz benchmark...");
            draw_ui();
            cur_bench = run_benchmark();
            snprintf(status_msg, sizeof(status_msg), "Bench: %luKB/s | %u.%uHz",
                     (unsigned long)cur_bench.flash_kbps,
                     (unsigned)(cur_bench.lcd_dhz / 10), (unsigned)(cur_bench.lcd_dhz % 10));
            dirty = true;
        }
        if (k2nd && !prev_2nd) {
            if (save_cfg()) {
                snprintf(status_msg, sizeof(status_msg), "Saved to AppVar PIBOCFG for PIBRAIN!");
            } else {
                snprintf(status_msg, sizeof(status_msg), "Save failed (check Archive space)");
            }
            dirty = true;
        }
        if (del && !prev_del) {
            ti_Delete(CFG_VAR_NAME);
            cfg.wait_states = 3;
            cfg.lcd_preset = 1;
            cfg.usb_mode = 0;
            apply_wait_states_safe(cfg.wait_states);
            restore_lcd_factory();
            cur_bench = run_benchmark();
            snprintf(status_msg, sizeof(status_msg), "Reset to Stock + deleted PIBOCFG.");
            dirty = true;
        }

        prev_up = up;
        prev_dn = dn;
        prev_lt = lt;
        prev_rt = rt;
        prev_ent = ent;
        prev_y = yeq;
        prev_2nd = k2nd;
        prev_del = del;

        if (dirty) {
            draw_ui();
        }
        if (safe_idle_ms(12)) {
            break;
        }
    }

    tmr2_stop();
    restore_lcd_factory();
    FLASH_WS_REG = orig_wait_states;
    kb_Reset();
    gfx_End();
    return 0;
}
