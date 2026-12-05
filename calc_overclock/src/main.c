/*
 * PIBOC v1.0 - TI-83 Premium CE / TI-84 Plus CE Hardware Overclock & Bench
 *
 * Honest hardware controls built on real eZ80 / PL111 / ST7789 registers:
 *   1) Flash Wait States (0xE00305): 4 (TI-OS) -> 3 (CEdev) -> 2 (Fast) -> 1 (Max)
 *      with Flash CRC safety check + real 48 MHz TIMER1 KB/s verification
 *   2) PL111 / ST7789 LCD Clock & Porch Overclock: Bus-Boost (~48Hz) .. 105Hz VSYNC
 *      with automatic 4-second [ENTER] keep guard (auto-reverts if unstable)
 *   3) USB Link Scheduler Profile (ASST=0 Zero-Sleep + 1024B Burst RX) saved in
 *      AppVar PIBOCFG for PIBRAIN.8xp (Note: FOTG210 USB PHY stays 12 Mbps Full-Speed)
 */

#include <fileioc.h>
#include <graphx.h>
#include <keypadc.h>
#include <lcddrvce.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>
#include <sys/lcd.h>
#include <sys/power.h>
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
static bool custom_vsync_active = false;
static char status_msg[40] = "Ready. Choose row & press [ENTER]!";
static uint8_t cursor = 0;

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
        crc += (crc << 1) + (crc << 4);
    }
    return crc;
}

static uint16_t measure_lcd_dhz(void) {
    gfx_Wait();
    timer_Disable(1);
    timer_Set(1, 0);
    timer_Enable(1, TIMER_CPU, TIMER_NOINT, TIMER_UP);
    for (uint8_t f = 0; f < 4; f++) {
        gfx_SwapDraw();
        gfx_Wait();
    }
    uint32_t ticks = timer_GetSafe(1, TIMER_UP);
    timer_Disable(1);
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

    /* 1. Flash Sequential Read (64 KB @ 0x020000) */
    timer_Disable(1);
    timer_Set(1, 0);
    timer_Enable(1, TIMER_CPU, TIMER_NOINT, TIMER_UP);
    r.flash_crc = flash_scan_crc(65536UL);
    uint32_t f_ticks = timer_GetSafe(1, TIMER_UP);
    timer_Disable(1);
    if (f_ticks > 0) {
        r.flash_kbps = (uint32_t)((64ULL * 48000000ULL) / f_ticks);
    }

    /* 2. SRAM Copy Bandwidth (64 * 2 KB = 128 KB) */
    timer_Disable(1);
    timer_Set(1, 0);
    timer_Enable(1, TIMER_CPU, TIMER_NOINT, TIMER_UP);
    volatile uint8_t sink = 0;
    for (uint8_t k = 0; k < 64; k++) {
        memcpy(ram_dst, ram_src, sizeof(ram_dst));
        sink ^= ram_dst[(uint16_t)k * 17U];
    }
    (void)sink;
    uint32_t r_ticks = timer_GetSafe(1, TIMER_UP);
    timer_Disable(1);
    if (r_ticks > 0) {
        r.ram_kbps = (uint32_t)((128ULL * 48000000ULL) / r_ticks);
    }

    /* 3. eZ80 ALU Integer Loop (20,000 MAC ops) */
    timer_Disable(1);
    timer_Set(1, 0);
    timer_Enable(1, TIMER_CPU, TIMER_NOINT, TIMER_UP);
    volatile uint24_t acc = 1;
    for (uint16_t it = 0; it < 20000U; it++) {
        acc = (acc * 33U) + it + 7U;
    }
    (void)acc;
    uint32_t a_ticks = timer_GetSafe(1, TIMER_UP);
    timer_Disable(1);
    if (a_ticks > 0) {
        r.alu_kops = (uint32_t)((20000ULL * 48000ULL) / a_ticks);
    }

    /* 4. Real VSYNC LCD Refresh Rate */
    r.lcd_dhz = measure_lcd_dhz();
    r.valid = true;
    return r;
}

static void restore_lcd_factory(void) {
    if (custom_vsync_active) {
        lcd_Init();
        lcd_SetNormalFrameRateControl(LCD_FRCTRL_DEFAULT);
        lcd_SetNormalBackPorchControl(LCD_BP_DEFAULT);
        lcd_SetRamInterface(LCD_RAMCTRL1_DEFAULT);
        lcd_Cleanup();
        custom_vsync_active = false;
    }
    memcpy((void *)&lcd_Timing0, &orig_timing, sizeof(orig_timing));
}

static uint16_t shrink_porch(uint16_t v, uint8_t pct, uint8_t min_v) {
    uint16_t nv = (v * pct) / 100U;
    if (nv < min_v) nv = min_v;
    if (nv > 255U) nv = 255U;
    return nv;
}

static void apply_lcd_preset(uint8_t preset) {
    restore_lcd_factory();
    pl111_timing_t t = orig_timing;

    if (preset == 0) {
        /* Bus Boost (~45-50 Hz): extra vertical porch cuts DMA memory bus load */
        uint16_t vfp = (uint16_t)t.VFP + 80U;
        t.VFP = (vfp > 250U) ? 250U : (uint8_t)vfp;
        memcpy((void *)&lcd_Timing0, &t, sizeof(t));
    } else if (preset == 2) {
        /* OC Fast (~75 Hz): trim horizontal/vertical porches by 45% */
        t.HFP = (uint8_t)shrink_porch(t.HFP, 55, 4);
        t.HBP = (uint8_t)shrink_porch(t.HBP, 55, 4);
        t.VFP = (uint8_t)shrink_porch(t.VFP, 50, 2);
        t.VBP = (uint8_t)shrink_porch(t.VBP, 50, 2);
        memcpy((void *)&lcd_Timing0, &t, sizeof(t));
    } else if (preset == 3) {
        /* OC Ultra: aggressive porch reduction + step PCD down by 1 if > 0 */
        t.HFP = 3;
        t.HBP = 3;
        t.VFP = 2;
        t.VBP = 2;
        uint8_t pcd = (uint8_t)((t.PCD_HI << 5) | t.PCD_LO);
        if (!t.BCD && pcd > 0) {
            pcd--;
            t.PCD_LO = pcd & 0x1F;
            t.PCD_HI = pcd >> 5;
        }
        memcpy((void *)&lcd_Timing0, &t, sizeof(t));
    } else if (preset >= 4) {
        /* VSYNC + ST7789 FRCTRL2 105 Hz panel clock */
        lcd_Init();
        lcd_SetNormalFrameRateControl(LCD_RTN_282 | LCD_NL_DEFAULT);
        lcd_SetNormalBackPorchControl(4);
        lcd_SetRamInterface(LCD_DM_VSYNC | LCD_RAM_RGB);
        lcd_Cleanup();
        custom_vsync_active = true;
        t.HFP = 4;
        t.HBP = 4;
        t.VFP = 2;
        t.VBP = 2;
        uint8_t pcd = (uint8_t)((t.PCD_HI << 5) | t.PCD_LO);
        if (!t.BCD && pcd > 0) {
            pcd--;
            t.PCD_LO = pcd & 0x1F;
            t.PCD_HI = pcd >> 5;
        }
        memcpy((void *)&lcd_Timing0, &t, sizeof(t));
    }
}

static bool apply_wait_states_safe(uint8_t ws) {
    if (ws < 1) ws = 1;
    if (ws > 4) ws = 4;
    FLASH_WS_REG = ws;
    uint32_t chk = flash_scan_crc(65536UL);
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
        case 3: return "OC Ultra ~90Hz*";
        case 4: return "VSYNC 105Hz*";
        default: return "Stock";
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
    gfx_PrintStringXY("48MHz TIMER1 BENCHMARK", 12, 152);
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
    gfx_PrintStringXY("[ENT]Set [Y=]Bench [2nd]Save [DEL]Rst", 6, 230);
    gfx_SwapDraw();
}

static bool confirm_keep_timing(void) {
    snprintf(status_msg, sizeof(status_msg), "KEEP LCD TIMING? [ENTER]=YES (4s!)");
    draw_ui();
    timer_Disable(1);
    timer_Set(1, 0);
    timer_Enable(1, TIMER_CPU, TIMER_NOINT, TIMER_UP);
    /* Wait up to 4 seconds (48,000,000 * 4 ticks) */
    while (timer_GetSafe(1, TIMER_UP) < 192000000UL) {
        kb_Scan();
        if (kb_Data[6] & kb_Enter) {
            timer_Disable(1);
            return true;
        }
        if ((kb_Data[6] & kb_Clear) || kb_On) {
            break;
        }
    }
    timer_Disable(1);
    return false;
}

int main(void) {
    kb_DisableOnLatch();
    kb_ClearOnLatch();

    orig_wait_states = FLASH_WS_REG;
    memcpy(&orig_timing, (const void *)&lcd_Timing0, sizeof(orig_timing));
    ref_flash_crc = flash_scan_crc(65536UL);

    load_cfg();
    gfx_Begin();
    gfx_SetDrawBuffer();
    init_palette();

    /* Measure baseline with current defaults */
    base_bench = run_benchmark();
    cur_bench = base_bench;
    draw_ui();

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
            if (!ws_ok) {
                cfg.wait_states = 3;
                snprintf(status_msg, sizeof(status_msg), "Flash CRC ERR at WS! Reverted to 3.");
            } else {
                apply_lcd_preset(cfg.lcd_preset);
                if (cfg.lcd_preset >= 3) {
                    if (!confirm_keep_timing()) {
                        cfg.lcd_preset = 1;
                        restore_lcd_factory();
                        snprintf(status_msg, sizeof(status_msg), "Reverted to Stock LCD timing.");
                    } else {
                        snprintf(status_msg, sizeof(status_msg), "Applied! Measuring bench...");
                    }
                } else {
                    snprintf(status_msg, sizeof(status_msg), "Applied OC settings! Benchmarking...");
                }
            }
            cur_bench = run_benchmark();
            snprintf(status_msg, sizeof(status_msg), "Applied! %luKB/s | %u.%uHz",
                     (unsigned long)cur_bench.flash_kbps,
                     (unsigned)(cur_bench.lcd_dhz / 10), (unsigned)(cur_bench.lcd_dhz % 10));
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
        delay(12);
    }

    restore_lcd_factory();
    FLASH_WS_REG = orig_wait_states;
    kb_Reset();
    gfx_End();
    return 0;
}
