/*
 * PIBRAIN v3.2 - Definitive Zero-Artifact, Wide-Res High-FPS eZ80 USB Client
 */

#include <compression.h>
#include <fileioc.h>
#include <graphx.h>
#include <keypadc.h>
#include <lcddrvce.h>
#include <srldrvce.h>
#include <stdbool.h>
#include <stdint.h>
#include <string.h>
#include <sys/lcd.h>
#include <tice.h>

extern void asm_row_3to4(uint8_t *dst, const uint8_t *src, uint8_t groups_x);
extern void asm_row_1to2(uint8_t *dst, const uint8_t *src, uint8_t w);
extern void asm_row_3to5(uint8_t *dst, const uint8_t *src, uint8_t groups_x);
extern void asm_row_1to4(uint8_t *dst, const uint8_t *src, uint8_t w);
extern void asm_row_1to5(uint8_t *dst, const uint8_t *src, uint8_t w);
extern void asm_row_2to5(uint8_t *dst, const uint8_t *src, uint8_t groups_x);
extern void asm_row_3to10(uint8_t *dst, const uint8_t *src, uint8_t groups_x);

#define SRL_BUF_SIZE     24576
#define MAX_PKT_PAYLOAD  10240
#define SCRATCH_SIZE     8192
#define READ_CHUNK_SIZE  1024
#define EARLY_ACK_CAP    8192

#define FLASH_WS_REG     (*(volatile uint8_t *)0xE00305)
#define OC_VAR_NAME      "PIBOCFG"
#define OC_MAGIC         "PBOC"

#define USB_TURBO_INIT_FLAGS \
    (USB_USE_OS_HEAP | USB_INIT_FLSZ_256 | USB_INIT_ASST_0 \
     | USB_INIT_EOF1_3 | USB_INIT_EOF2_0 | USB_INIT_UNKNOWN)

typedef struct __attribute__((packed)) {
    char    magic[4];
    uint8_t version;
    uint8_t wait_states;
    uint8_t lcd_preset;
    uint8_t usb_mode;
} pb_oc_cfg_t;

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

#define PB_MAGIC0        0x50 /* 'P' */
#define PB_MAGIC1        0x42 /* 'B' */

#define PB_CMD_PING         0x01
#define PB_CMD_SET_PALETTE  0x02
#define PB_CMD_CLEAR        0x03
#define PB_CMD_RECT_RAW     0x10
#define PB_CMD_RECT_RLE     0x11
#define PB_CMD_RECT_LZ4     0x12
#define PB_CMD_HALF_RAW     0x13
#define PB_CMD_HALF_RLE     0x14
#define PB_CMD_HALF_LZ4     0x15
#define PB_CMD_THREE_RAW    0x16
#define PB_CMD_THREE_RLE    0x17
#define PB_CMD_THREE_LZ4    0x18
#define PB_CMD_FIVE_RAW     0x19
#define PB_CMD_FIVE_RLE     0x1A
#define PB_CMD_FIVE_LZ4     0x1B
#define PB_CMD_TWO5_RAW     0x1C /* 128x96 -> 2:5 */
#define PB_CMD_TWO5_RLE     0x1D
#define PB_CMD_TWO5_LZ4     0x1E
#define PB_CMD_THREE10_RAW  0x1F /* 96x72 -> 3:10 */
#define PB_CMD_THREE10_RLE  0x20
#define PB_CMD_THREE10_LZ4  0x21
#define PB_CMD_FOUR_RAW     0x22 /* 80x60 -> 4x */
#define PB_CMD_FOUR_RLE     0x23
#define PB_CMD_FOUR_LZ4     0x24
#define PB_CMD_UX5_RAW      0x25 /* 64x48 -> 5x */
#define PB_CMD_UX5_RLE      0x26
#define PB_CMD_UX5_LZ4      0x27
#define PB_CMD_SYNC         0xFF

#define PB_FLAG_SYNC        0x01

typedef struct __attribute__((packed)) {
    uint8_t magic0;
    uint8_t magic1;
    uint8_t cmd;
    uint8_t flags;
    uint8_t seq;
    uint16_t x;
    uint8_t y;
    uint8_t h;
    uint16_t w;
    uint16_t len;
    uint8_t hdr_chk;
    uint16_t pay_chk;
} pb_hdr_t; /* 16 bytes */

typedef struct __attribute__((packed)) {
    uint8_t magic0;   /* 'T' */
    uint8_t magic1;   /* 'I' */
    uint8_t seq;
    uint8_t flags;
    uint8_t ack_seq;
    uint8_t rx_err;
    uint8_t kb[7];    /* kb_Data[1..7] */
    uint8_t checksum;
} ti_input_t; /* 14 bytes */

_Static_assert(sizeof(pb_hdr_t) == 16, "pb_hdr_t must be 16 bytes");
_Static_assert(sizeof(ti_input_t) == 14, "ti_input_t must be 14 bytes");

typedef enum {
    RX_MAGIC0 = 0,
    RX_MAGIC1,
    RX_HDR,
    RX_PAYLOAD
} rx_state_t;

static srl_device_t srl;
static bool has_srl_device = false;
static bool pending_srl_open = false;
static bool link_active = false;
static bool splash_dirty = true;
static uint8_t open_error_code = 0;

static uint8_t srl_buf[SRL_BUF_SIZE];
static uint8_t pkt_buf[MAX_PKT_PAYLOAD];
static uint8_t scratch_buf[SCRATCH_SIZE];
static uint8_t io_chunk[READ_CHUNK_SIZE];

static rx_state_t rx_state = RX_MAGIC0;
static pb_hdr_t cur_hdr;
static uint8_t hdr_bytes_read = 0;
static uint16_t payload_bytes_read = 0;
static uint16_t rx_idle_ticks = 0;

static uint8_t kb_prev[7];
static uint8_t kb_curr[7];
static uint8_t tx_seq = 0;
static uint8_t last_ack_seq = 0;
static uint8_t rx_err_cnt = 0;
static uint8_t cur_batch_seq = 0;
static bool cur_batch_bad = false;
static uint16_t idle_ticks = 0;

#define COL_BG      0x04
#define COL_CARD    0x25
#define COL_BORDER  0x17
#define COL_WHITE   0xFF
#define COL_GRAY    0xB6
#define COL_GREEN   0x34
#define COL_YELLOW  0xFC
#define COL_RED     0xE0

static void init_rgb332_palette(void) {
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
    gfx_SetPalette(pal, sizeof(pal), 0);
}

static void reset_rx_parser(void) {
    rx_state = RX_MAGIC0;
    hdr_bytes_read = 0;
    payload_bytes_read = 0;
    rx_idle_ticks = 0;
}

static pl111_timing_t orig_lcd_timing;
static bool oc_vsync_used = false;
static pb_oc_cfg_t oc_cfg = { "PBOC", 1, 3, 1, 1 };

static void load_and_apply_oc(void) {
    memcpy(&orig_lcd_timing, (const void *)&lcd_Timing0, sizeof(orig_lcd_timing));
    /* Hold [MODE] on launch for pure stock safety fallback */
    kb_Scan();
    if (kb_Data[1] & kb_Mode) {
        oc_cfg.wait_states = 3;
        oc_cfg.lcd_preset = 1;
        oc_cfg.usb_mode = 0;
        return;
    }

    uint8_t h = ti_Open(OC_VAR_NAME, "r");
    if (h) {
        pb_oc_cfg_t tmp;
        if (ti_Read(&tmp, sizeof(tmp), 1, h) == 1 &&
            memcmp(tmp.magic, OC_MAGIC, 4) == 0 &&
            tmp.version == 1) {
            if (tmp.wait_states >= 1 && tmp.wait_states <= 4) oc_cfg.wait_states = tmp.wait_states;
            if (tmp.lcd_preset <= 4) oc_cfg.lcd_preset = tmp.lcd_preset;
            if (tmp.usb_mode <= 1) oc_cfg.usb_mode = tmp.usb_mode;
        }
        ti_Close(h);
    }

    FLASH_WS_REG = oc_cfg.wait_states;
    pl111_timing_t t = orig_lcd_timing;
    if (oc_cfg.lcd_preset == 0) {
        uint16_t vfp = (uint16_t)t.VFP + 80U;
        t.VFP = (vfp > 250U) ? 250U : (uint8_t)vfp;
        memcpy((void *)&lcd_Timing0, &t, sizeof(t));
    } else if (oc_cfg.lcd_preset == 2) {
        uint16_t hfp = ((uint16_t)t.HFP * 55U) / 100U;
        uint16_t hbp = ((uint16_t)t.HBP * 55U) / 100U;
        uint16_t vfp = ((uint16_t)t.VFP * 50U) / 100U;
        uint16_t vbp = ((uint16_t)t.VBP * 50U) / 100U;
        t.HFP = (uint8_t)(hfp < 4U ? 4U : hfp);
        t.HBP = (uint8_t)(hbp < 4U ? 4U : hbp);
        t.VFP = (uint8_t)(vfp < 2U ? 2U : vfp);
        t.VBP = (uint8_t)(vbp < 2U ? 2U : vbp);
        memcpy((void *)&lcd_Timing0, &t, sizeof(t));
    } else if (oc_cfg.lcd_preset == 3) {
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
    } else if (oc_cfg.lcd_preset >= 4) {
        lcd_Init();
        lcd_SetNormalFrameRateControl(LCD_RTN_282 | LCD_NL_DEFAULT);
        lcd_SetNormalBackPorchControl(4);
        lcd_SetRamInterface(LCD_DM_VSYNC | LCD_RAM_RGB);
        lcd_Cleanup();
        oc_vsync_used = true;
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

static void restore_oc_timing(void) {
    if (oc_vsync_used) {
        lcd_Init();
        lcd_SetNormalFrameRateControl(LCD_FRCTRL_DEFAULT);
        lcd_SetNormalBackPorchControl(LCD_BP_DEFAULT);
        lcd_SetRamInterface(LCD_RAMCTRL1_DEFAULT);
        lcd_Cleanup();
        oc_vsync_used = false;
    }
    memcpy((void *)&lcd_Timing0, &orig_lcd_timing, sizeof(orig_lcd_timing));
}

static void draw_waiting_screen(void) {
    if (link_active) return;

    init_rgb332_palette();
    gfx_FillScreen(COL_BG);

    gfx_SetColor(COL_CARD);
    gfx_FillRectangle_NoClip(16, 20, 288, 200);
    gfx_SetColor(COL_BORDER);
    gfx_Rectangle_NoClip(16, 20, 288, 200);
    gfx_Rectangle_NoClip(17, 21, 286, 198);

    gfx_SetTextTransparentColor(0x01);
    gfx_SetTextBGColor(COL_CARD);

    gfx_SetTextScale(2, 2);
    gfx_SetTextFGColor(COL_WHITE);
    gfx_PrintStringXY("PIBos USB v3.3", 48, 34);

    gfx_SetTextScale(1, 1);
    gfx_SetTextFGColor(COL_BORDER);
    gfx_PrintStringXY("Wide 64..320 + OC Profile Ready", 40, 58);

    gfx_SetColor(COL_BORDER);
    gfx_HorizLine_NoClip(28, 74, 264);

    if (open_error_code != 0) {
        gfx_SetColor(COL_RED);
        gfx_FillRectangle_NoClip(28, 86, 264, 24);
        gfx_SetTextBGColor(COL_RED);
        gfx_SetTextFGColor(COL_WHITE);
        gfx_PrintStringXY("USB Serial Init Error!", 44, 94);
    } else if (!has_srl_device) {
        gfx_SetColor(0x00);
        gfx_FillRectangle_NoClip(28, 86, 264, 24);
        gfx_SetTextBGColor(0x00);
        gfx_SetTextFGColor(COL_YELLOW);
        gfx_PrintStringXY("Waiting for Raspberry Pi USB...", 46, 94);
    } else {
        gfx_SetColor(COL_GREEN);
        gfx_FillRectangle_NoClip(28, 86, 264, 24);
        gfx_SetTextBGColor(COL_GREEN);
        gfx_SetTextFGColor(0x00);
        gfx_PrintStringXY("USB Connected! Waiting Pi stream", 40, 94);
    }

    gfx_SetTextBGColor(COL_CARD);
    gfx_SetTextFGColor(COL_GRAY);
    gfx_PrintStringXY("Hotkeys:", 32, 126);
    gfx_SetTextFGColor(COL_WHITE);
    gfx_PrintStringXY("[MODE] GAME/abc/MOUSE", 32, 140);
    gfx_PrintStringXY("[STAT] Res 64..320 & Global Mode", 32, 154);
    gfx_PrintStringXY("[GRAPH]+[ANNUL/CLEAR] Exit App", 32, 168);

    gfx_SetTextFGColor(COL_YELLOW);
    gfx_PrintStringXY("Press [ON] anytime to exit to TI-OS", 38, 196);
}

static usb_error_t handle_usb_event(usb_event_t event, void *event_data,
                                    usb_callback_data_t *callback_data) {
    usb_error_t err = srl_UsbEventCallback(event, event_data, callback_data);
    if (err != USB_SUCCESS) {
        return err;
    }

    if (event == USB_DEVICE_CONNECTED_EVENT && !(usb_GetRole() & USB_ROLE_DEVICE)) {
        usb_ResetDevice((usb_device_t)event_data);
    }

    if (event == USB_HOST_CONFIGURE_EVENT ||
        (event == USB_DEVICE_ENABLED_EVENT && !(usb_GetRole() & USB_ROLE_DEVICE))) {
        if (has_srl_device) {
            srl_Close(&srl);
            has_srl_device = false;
            link_active = false;
            splash_dirty = true;
            reset_rx_parser();
        }
        pending_srl_open = true;
        open_error_code = 0;
    }

    if (event == USB_DEVICE_DISCONNECTED_EVENT || event == USB_DEVICE_DISABLED_EVENT) {
        usb_device_t dev = (usb_device_t)event_data;
        if (has_srl_device && dev == srl.dev) {
            srl_Close(&srl);
            has_srl_device = false;
            pending_srl_open = false;
            link_active = false;
            splash_dirty = true;
            reset_rx_parser();
        }
    }

    return USB_SUCCESS;
}

static bool send_input_packet(void) {
    if (!has_srl_device) return false;

    ti_input_t pkt;
    pkt.magic0 = 'T';
    pkt.magic1 = 'I';
    pkt.seq = tx_seq++;
    pkt.flags = link_active ? 1 : 0;
    pkt.ack_seq = last_ack_seq;
    pkt.rx_err = rx_err_cnt;

    uint8_t sum = pkt.magic0 ^ pkt.magic1 ^ pkt.seq ^ pkt.flags ^ pkt.ack_seq ^ pkt.rx_err;
    for (uint8_t i = 0; i < 7; i++) {
        pkt.kb[i] = kb_curr[i];
        sum ^= pkt.kb[i];
    }
    pkt.checksum = sum;

    int res = srl_Write(&srl, &pkt, sizeof(pkt));
    if (res < 0) {
        srl_Close(&srl);
        has_srl_device = false;
        link_active = false;
        splash_dirty = true;
        reset_rx_parser();
        return false;
    }
    return res == (int)sizeof(pkt);
}

static void report_rx_error(void) {
    rx_err_cnt++;
    cur_batch_bad = true;
    if (send_input_packet()) {
        memcpy(kb_prev, kb_curr, sizeof(kb_prev));
        idle_ticks = 0;
        usb_HandleEvents();
    }
}

static bool verify_lz4_exact(const uint8_t *src, uint16_t src_len, uint16_t expected_out) {
    if (src_len == 0 || expected_out == 0 || src[0] == 0x00) {
        return false;
    }
    const uint8_t *ip = src;
    const uint8_t *iend = src + src_len;
    uint24_t out_pos = 0;

    while (ip < iend) {
        uint8_t token = *ip++;
        uint24_t lit_len = token >> 4;
        if (lit_len == 15U) {
            uint8_t s;
            do {
                if (ip >= iend) return false;
                s = *ip++;
                lit_len += s;
                if (out_pos + lit_len > expected_out) return false;
            } while (s == 255U);
        }
        if ((uint24_t)(iend - ip) < lit_len) return false;
        if (out_pos + lit_len > expected_out) return false;
        ip += lit_len;
        out_pos += lit_len;
        if (ip >= iend) {
            if ((token & 0x0FU) != 0U) return false;
            break;
        }

        if ((uint24_t)(iend - ip) < 2U) return false;
        uint16_t offset = (uint16_t)ip[0] | ((uint16_t)ip[1] << 8);
        ip += 2;
        if (offset == 0 || (uint24_t)offset > out_pos) return false;

        uint24_t match_len = (uint24_t)(token & 0x0FU) + 4U;
        if ((token & 0x0FU) == 15U) {
            uint8_t s;
            do {
                if (ip >= iend) return false;
                s = *ip++;
                match_len += s;
                if (out_pos + match_len > expected_out) return false;
            } while (s == 255U);
        }
        if (out_pos + match_len > expected_out) return false;
        out_pos += match_len;
    }
    return out_pos == expected_out;
}

static void decode_rle_to_buf(uint8_t *dst, uint24_t total_out,
                              const uint8_t *src, uint16_t src_len) {
    const uint8_t *end = src + src_len;
    uint24_t written = 0;

    while (src < end && written < total_out) {
        uint8_t ctrl = *src++;
        if (ctrl & 0x80) {
            if (src >= end) break;
            uint24_t run = (uint24_t)(ctrl & 0x7F) + 2U;
            uint8_t val = *src++;
            if (written + run > total_out) run = total_out - written;
            memset(dst + written, val, run);
            written += run;
        } else {
            uint24_t lit = (uint24_t)(ctrl & 0x7F) + 1U;
            uint24_t avail = (uint24_t)(end - src);
            if (lit > avail) lit = avail;
            if (written + lit > total_out) lit = total_out - written;
            memcpy(dst + written, src, lit);
            src += lit;
            written += lit;
        }
    }
}

static void decode_rle_to_screen(uint16_t x, uint8_t y, uint16_t w, uint8_t h,
                                 const uint8_t *src, uint16_t src_len) {
    const uint8_t *end = src + src_len;
    uint8_t *dst_row = &gfx_vbuffer[y][x];
    uint16_t col = 0;
    uint8_t row = 0;

    while (src < end && row < h) {
        uint8_t ctrl = *src++;
        if (ctrl & 0x80) {
            if (src >= end) break;
            uint16_t count = (uint16_t)(ctrl & 0x7F) + 2U;
            uint8_t val = *src++;
            while (count > 0 && row < h) {
                uint16_t avail = w - col;
                uint16_t chunk = (count < avail) ? count : avail;
                memset(dst_row + col, val, chunk);
                col += chunk;
                count -= chunk;
                if (col >= w) {
                    col = 0;
                    row++;
                    dst_row += GFX_LCD_WIDTH;
                }
            }
        } else {
            uint16_t count = (uint16_t)(ctrl & 0x7F) + 1U;
            while (count > 0 && row < h && src < end) {
                uint16_t rem = (uint16_t)(end - src);
                uint16_t avail = w - col;
                uint16_t chunk = (count < avail) ? count : avail;
                if (chunk > rem) chunk = rem;
                memcpy(dst_row + col, src, chunk);
                src += chunk;
                col += chunk;
                count -= chunk;
                if (col >= w) {
                    col = 0;
                    row++;
                    dst_row += GFX_LCD_WIDTH;
                }
            }
        }
    }
}

static void blit_rect_raw(uint16_t x, uint8_t y, uint16_t w, uint8_t h, const uint8_t *src) {
    if (x == 0 && w == GFX_LCD_WIDTH) {
        memcpy(&gfx_vbuffer[y][0], src, (uint24_t)w * h);
        return;
    }
    uint8_t *dst_row = &gfx_vbuffer[y][x];
    for (uint8_t r = 0; r < h; r++) {
        memcpy(dst_row, src, w);
        src += w;
        dst_row += GFX_LCD_WIDTH;
    }
}

static void blit_int_1toN(uint16_t x, uint8_t y, uint16_t w, uint8_t h,
                          const uint8_t *src, uint8_t scale) {
    uint8_t *dst_row = &gfx_vbuffer[(uint16_t)y * scale][(uint16_t)x * scale];
    uint16_t dst_w = w * scale;
    uint16_t step = (uint16_t)GFX_LCD_WIDTH * scale;
    uint8_t sw = (uint8_t)w;
    for (uint8_t r = 0; r < h; r++) {
        if (scale == 2) asm_row_1to2(dst_row, src, sw);
        else if (scale == 4) asm_row_1to4(dst_row, src, sw);
        else asm_row_1to5(dst_row, src, sw);
        for (uint8_t k = 1; k < scale; k++) {
            memcpy(dst_row + (uint16_t)GFX_LCD_WIDTH * k, dst_row, dst_w);
        }
        src += w;
        dst_row += step;
    }
}

/* Exact 3:4 upscale from 240x180 space into 320x240 LCD VRAM (requires multiples of 3) */
static void blit_3to4(uint16_t x, uint8_t y, uint16_t w, uint8_t h, const uint8_t *src) {
    uint16_t dst_x = (uint16_t)((x / 3U) * 4U);
    uint8_t dst_y = (uint8_t)((y / 3U) * 4U);
    uint8_t gx = (uint8_t)(w / 3U);
    uint8_t gy = (uint8_t)(h / 3U);
    uint16_t dst_w = (uint16_t)gx * 4U;

    uint8_t *dst_row = &gfx_vbuffer[dst_y][dst_x];
    for (uint8_t rg = 0; rg < gy; rg++) {
        asm_row_3to4(dst_row, src, gx);
        src += w;
        dst_row += GFX_LCD_WIDTH;

        asm_row_3to4(dst_row, src, gx);
        memcpy(dst_row + GFX_LCD_WIDTH, dst_row, dst_w);
        src += w;
        dst_row += GFX_LCD_WIDTH * 2U;

        asm_row_3to4(dst_row, src, gx);
        src += w;
        dst_row += GFX_LCD_WIDTH;
    }
}

/* Exact 3:5 upscale from 192x144 space into 320x240 LCD VRAM (requires multiples of 3) */
static void blit_3to5(uint16_t x, uint8_t y, uint16_t w, uint8_t h, const uint8_t *src) {
    uint16_t dst_x = (uint16_t)((x / 3U) * 5U);
    uint8_t dst_y = (uint8_t)((y / 3U) * 5U);
    uint8_t gx = (uint8_t)(w / 3U);
    uint8_t gy = (uint8_t)(h / 3U);
    uint16_t dst_w = (uint16_t)gx * 5U;

    uint8_t *dst_row = &gfx_vbuffer[dst_y][dst_x];
    for (uint8_t rg = 0; rg < gy; rg++) {
        asm_row_3to5(dst_row, src, gx);
        memcpy(dst_row + GFX_LCD_WIDTH, dst_row, dst_w);
        src += w;

        asm_row_3to5(dst_row + GFX_LCD_WIDTH * 2U, src, gx);
        src += w;

        asm_row_3to5(dst_row + GFX_LCD_WIDTH * 3U, src, gx);
        memcpy(dst_row + GFX_LCD_WIDTH * 4U, dst_row + GFX_LCD_WIDTH * 3U, dst_w);
        src += w;

        dst_row += GFX_LCD_WIDTH * 5U;
    }
}

/* Exact 2:5 upscale from 128x96 space into 320x240 LCD VRAM (requires multiples of 2) */
static void blit_2to5(uint16_t x, uint8_t y, uint16_t w, uint8_t h, const uint8_t *src) {
    uint16_t dst_x = (uint16_t)((x / 2U) * 5U);
    uint8_t dst_y = (uint8_t)((y / 2U) * 5U);
    uint8_t gx = (uint8_t)(w / 2U);
    uint8_t gy = (uint8_t)(h / 2U);
    uint16_t dst_w = (uint16_t)gx * 5U;

    uint8_t *dst_row = &gfx_vbuffer[dst_y][dst_x];
    for (uint8_t rg = 0; rg < gy; rg++) {
        asm_row_2to5(dst_row, src, gx);
        memcpy(dst_row + GFX_LCD_WIDTH, dst_row, dst_w);
        memcpy(dst_row + GFX_LCD_WIDTH * 2U, dst_row, dst_w);
        src += w;

        uint8_t *bot = dst_row + GFX_LCD_WIDTH * 3U;
        asm_row_2to5(bot, src, gx);
        memcpy(bot + GFX_LCD_WIDTH, bot, dst_w);
        src += w;

        dst_row += GFX_LCD_WIDTH * 5U;
    }
}

/* Exact 3:10 upscale from 96x72 space into 320x240 LCD VRAM (requires multiples of 3) */
static void blit_3to10(uint16_t x, uint8_t y, uint16_t w, uint8_t h, const uint8_t *src) {
    uint16_t dst_x = (uint16_t)((x / 3U) * 10U);
    uint8_t dst_y = (uint8_t)((y / 3U) * 10U);
    uint8_t gx = (uint8_t)(w / 3U);
    uint8_t gy = (uint8_t)(h / 3U);
    uint16_t dst_w = (uint16_t)gx * 10U;

    uint8_t *dst_row = &gfx_vbuffer[dst_y][dst_x];
    for (uint8_t rg = 0; rg < gy; rg++) {
        asm_row_3to10(dst_row, src, gx);
        memcpy(dst_row + GFX_LCD_WIDTH, dst_row, dst_w);
        memcpy(dst_row + GFX_LCD_WIDTH * 2U, dst_row, dst_w);
        src += w;

        uint8_t *mid = dst_row + GFX_LCD_WIDTH * 3U;
        asm_row_3to10(mid, src, gx);
        memcpy(mid + GFX_LCD_WIDTH, mid, dst_w);
        memcpy(mid + GFX_LCD_WIDTH * 2U, mid, dst_w);
        memcpy(mid + GFX_LCD_WIDTH * 3U, mid, dst_w);
        src += w;

        uint8_t *bot = dst_row + GFX_LCD_WIDTH * 7U;
        asm_row_3to10(bot, src, gx);
        memcpy(bot + GFX_LCD_WIDTH, bot, dst_w);
        memcpy(bot + GFX_LCD_WIDTH * 2U, bot, dst_w);
        src += w;

        dst_row += GFX_LCD_WIDTH * 10U;
    }
}

typedef struct {
    uint16_t max_w;
    uint8_t max_h;
    uint8_t align;
} blit_spec_t;

static const blit_spec_t blit_specs[8] = {
    {320, 240, 1}, /* mode 0: 0x10..0x12 320x240 1x */
    {160, 120, 1}, /* mode 1: 0x13..0x15 160x120 2x */
    {240, 180, 3}, /* mode 2: 0x16..0x18 240x180 3:4 */
    {192, 144, 3}, /* mode 3: 0x19..0x1B 192x144 3:5 */
    {128,  96, 2}, /* mode 4: 0x1C..0x1E 128x96  2:5 */
    { 96,  72, 3}, /* mode 5: 0x1F..0x21 96x72   3:10 */
    { 80,  60, 1}, /* mode 6: 0x22..0x24 80x60   4x */
    { 64,  48, 1}, /* mode 7: 0x25..0x27 64x48   5x */
};

static void blit_by_mode(uint8_t mode, uint16_t x, uint8_t y, uint16_t w, uint8_t h, const uint8_t *src) {
    switch (mode) {
        case 0: blit_rect_raw(x, y, w, h, src); break;
        case 1: blit_int_1toN(x, y, w, h, src, 2); break;
        case 2: blit_3to4(x, y, w, h, src); break;
        case 3: blit_3to5(x, y, w, h, src); break;
        case 4: blit_2to5(x, y, w, h, src); break;
        case 5: blit_3to10(x, y, w, h, src); break;
        case 6: blit_int_1toN(x, y, w, h, src, 4); break;
        default: blit_int_1toN(x, y, w, h, src, 5); break;
    }
}

static bool verify_payload_checksum(void) {
    uint8_t s1 = 0x5A;
    uint8_t s2 = 0xA5;
    const uint8_t *p = pkt_buf;
    uint16_t n = cur_hdr.len;
    while (n--) {
        s1 = (uint8_t)(s1 + *p++);
        s2 = (uint8_t)(s2 + s1);
    }
    uint16_t chk = (uint16_t)s1 | ((uint16_t)s2 << 8);
    return chk == cur_hdr.pay_chk;
}

static bool try_early_ack(bool need_reply, uint8_t seq, uint16_t len, uint8_t cmd) {
    if (need_reply && !cur_batch_bad && seq != 0) {
        last_ack_seq = seq;
    }
    if (need_reply && len <= EARLY_ACK_CAP && cmd != PB_CMD_PING && cmd != PB_CMD_SYNC) {
        usb_HandleEvents();
        if (send_input_packet()) {
            memcpy(kb_prev, kb_curr, sizeof(kb_prev));
            idle_ticks = 0;
            usb_HandleEvents();
            return true;
        }
    }
    return false;
}

static void execute_packet(void) {
    uint8_t seq = cur_hdr.seq;
    if (seq != 0 && seq != cur_batch_seq) {
        cur_batch_seq = seq;
        cur_batch_bad = false;
    }

    if (cur_hdr.len > 0 && !verify_payload_checksum()) {
        report_rx_error();
        return;
    }

    uint8_t cmd = cur_hdr.cmd;
    uint16_t x = cur_hdr.x;
    uint8_t y = cur_hdr.y;
    uint16_t w = cur_hdr.w;
    uint8_t h = cur_hdr.h;
    uint16_t len = cur_hdr.len;
    bool need_reply = (cur_hdr.flags & PB_FLAG_SYNC) != 0;
    bool ack_sent_early = false;
    bool ok = true;

    if (cmd >= PB_CMD_RECT_RAW && cmd <= PB_CMD_UX5_LZ4) {
        uint8_t rel = cmd - PB_CMD_RECT_RAW;
        uint8_t mode = 0;
        while (rel >= 3U) {
            mode++;
            rel -= 3U;
        }
        uint8_t codec = rel;
        const blit_spec_t *sp = &blit_specs[mode];
        uint24_t raw_bytes = (uint24_t)w * h;

        if (w == 0 || h == 0 ||
            (uint24_t)x + w > sp->max_w || (uint24_t)y + h > sp->max_h ||
            (sp->align == 2U && (((x | y | w | h) & 1U) != 0U)) ||
            (sp->align == 3U && ((x % 3U) != 0U || (y % 3U) != 0U || (w % 3U) != 0U || (h % 3U) != 0U))) {
            ok = false;
        } else if (codec == 0U) {
            if (len < raw_bytes) {
                ok = false;
            } else {
                link_active = true;
                ack_sent_early = try_early_ack(need_reply, seq, len, cmd);
                if (!has_srl_device) return;
                blit_by_mode(mode, x, y, w, h, pkt_buf);
            }
        } else if (codec == 1U) {
            if (mode != 0U && raw_bytes > SCRATCH_SIZE) {
                ok = false;
            } else {
                link_active = true;
                ack_sent_early = try_early_ack(need_reply, seq, len, cmd);
                if (!has_srl_device) return;
                if (mode == 0U && raw_bytes > SCRATCH_SIZE) {
                    decode_rle_to_screen(x, y, w, h, pkt_buf, len);
                } else {
                    decode_rle_to_buf(scratch_buf, raw_bytes, pkt_buf, len);
                    blit_by_mode(mode, x, y, w, h, scratch_buf);
                }
            }
        } else {
            if (raw_bytes > SCRATCH_SIZE || !verify_lz4_exact(pkt_buf, len, (uint16_t)raw_bytes)) {
                ok = false;
            } else {
                link_active = true;
                ack_sent_early = try_early_ack(need_reply, seq, len, cmd);
                if (!has_srl_device) return;
                if (mode == 0U && x == 0 && w == GFX_LCD_WIDTH) {
                    lz4_Decompress_Block(&gfx_vbuffer[y][0], pkt_buf, len);
                } else {
                    lz4_Decompress_Block(scratch_buf, pkt_buf, len);
                    blit_by_mode(mode, x, y, w, h, scratch_buf);
                }
            }
        }
    } else {
        switch (cmd) {
            case PB_CMD_PING:
                need_reply = true;
                break;

            case PB_CMD_SET_PALETTE:
                if (x <= 255 && w > 0 && (uint24_t)x + w <= 256 && len >= (uint24_t)w * 2U) {
                    link_active = true;
                    ack_sent_early = try_early_ack(need_reply, seq, len, cmd);
                    if (!has_srl_device) return;
                    gfx_SetPalette(pkt_buf, (uint24_t)w * 2U, (uint8_t)x);
                } else {
                    ok = false;
                }
                break;

            case PB_CMD_CLEAR:
                link_active = true;
                ack_sent_early = try_early_ack(need_reply, seq, len, cmd);
                if (!has_srl_device) return;
                gfx_FillScreen(cur_hdr.flags);
                break;

            case PB_CMD_SYNC:
                link_active = true;
                need_reply = true;
                break;

            default:
                ok = false;
                break;
        }
    }

    if (!ok) {
        report_rx_error();
        return;
    }

    if (need_reply && !ack_sent_early) {
        if (seq != 0 && !cur_batch_bad) {
            last_ack_seq = seq;
        }
        usb_HandleEvents();
        if (send_input_packet()) {
            memcpy(kb_prev, kb_curr, sizeof(kb_prev));
            idle_ticks = 0;
            usb_HandleEvents();
        }
    }
}

static bool valid_header_checksum(void) {
    const uint8_t *b = (const uint8_t *)&cur_hdr;
    uint8_t x = 0xA5;
    for (uint8_t i = 0; i < 13; i++) {
        x ^= b[i];
    }
    return x == cur_hdr.hdr_chk;
}

static void feed_rx_bytes(const uint8_t *data, uint16_t n) {
    uint16_t i = 0;
    while (i < n) {
        switch (rx_state) {
            case RX_MAGIC0:
                if (data[i++] == PB_MAGIC0) {
                    rx_state = RX_MAGIC1;
                }
                break;

            case RX_MAGIC1:
                if (data[i] == PB_MAGIC1) {
                    i++;
                    ((uint8_t *)&cur_hdr)[0] = PB_MAGIC0;
                    ((uint8_t *)&cur_hdr)[1] = PB_MAGIC1;
                    hdr_bytes_read = 2;
                    rx_state = RX_HDR;
                } else if (data[i] == PB_MAGIC0) {
                    i++;
                } else {
                    i++;
                    rx_state = RX_MAGIC0;
                }
                break;

            case RX_HDR: {
                uint8_t need = sizeof(pb_hdr_t) - hdr_bytes_read;
                uint16_t avail = n - i;
                uint8_t take = (avail < need) ? (uint8_t)avail : need;
                memcpy(((uint8_t *)&cur_hdr) + hdr_bytes_read, data + i, take);
                hdr_bytes_read += take;
                i += take;

                if (hdr_bytes_read == sizeof(pb_hdr_t)) {
                    if (!valid_header_checksum() || cur_hdr.len > MAX_PKT_PAYLOAD) {
                        report_rx_error();
                        reset_rx_parser();
                    } else if (cur_hdr.len == 0) {
                        execute_packet();
                        reset_rx_parser();
                    } else {
                        payload_bytes_read = 0;
                        rx_state = RX_PAYLOAD;
                    }
                }
                break;
            }

            case RX_PAYLOAD: {
                uint16_t need = cur_hdr.len - payload_bytes_read;
                uint16_t avail = n - i;
                uint16_t take = (avail < need) ? avail : need;
                memcpy(pkt_buf + payload_bytes_read, data + i, take);
                payload_bytes_read += take;
                i += take;

                if (payload_bytes_read == cur_hdr.len) {
                    execute_packet();
                    reset_rx_parser();
                }
                break;
            }
        }
    }
}

static void try_open_serial(void) {
    pending_srl_open = false;
    usb_device_t dev = usb_FindDevice(NULL, NULL, USB_SKIP_HUBS);
    if (!dev) return;

    srl_error_t err = srl_Open(&srl, dev, srl_buf, sizeof(srl_buf), SRL_INTERFACE_ANY, 115200);
    if (err == SRL_SUCCESS) {
        has_srl_device = true;
        open_error_code = 0;
        last_ack_seq = 0;
        cur_batch_seq = 0;
        cur_batch_bad = false;
        splash_dirty = true;
        reset_rx_parser();
    } else {
        open_error_code = (uint8_t)(-err);
        splash_dirty = true;
    }
}

int main(void) {
    kb_DisableOnLatch();
    kb_ClearOnLatch();
    kb_SetMode(MODE_3_CONTINUOUS);
    memset(kb_prev, 0, sizeof(kb_prev));
    memset(kb_curr, 0, sizeof(kb_curr));

    gfx_Begin();
    gfx_SetDrawScreen();
    load_and_apply_oc();
    draw_waiting_screen();
    splash_dirty = false;

    const usb_standard_descriptors_t *desc = srl_GetCDCStandardDescriptors();
    usb_init_flags_t uflags = oc_cfg.usb_mode ? USB_TURBO_INIT_FLAGS : USB_DEFAULT_INIT_FLAGS;
    usb_error_t usb_err = usb_Init(handle_usb_event, NULL, desc, uflags);
    if (usb_err != USB_SUCCESS) {
        open_error_code = (uint8_t)usb_err;
        draw_waiting_screen();
        while (!kb_On) {
            /* Continuous hardware keypad scan; zero busy-wait */
        }
        restore_oc_timing();
        usb_Cleanup();
        kb_Reset();
        gfx_End();
        return 1;
    }

    while (!kb_On) {
        usb_HandleEvents();

        if (pending_srl_open && !has_srl_device) {
            try_open_serial();
        }

        if (splash_dirty && !link_active) {
            draw_waiting_screen();
            splash_dirty = false;
        }

        bool keys_changed = false;
        for (uint8_t i = 0; i < 7; i++) {
            uint8_t val = kb_Data[i + 1];
            if (val != kb_prev[i]) {
                keys_changed = true;
            }
            kb_curr[i] = val;
        }

        if (has_srl_device) {
            bool got_any = false;
            uint8_t burst_spins = 0;
            for (uint16_t iter = 0; iter < 512U; iter++) {
                if (kb_On) break;
                usb_HandleEvents();
                int n;
                if (rx_state == RX_PAYLOAD) {
                    uint16_t need = cur_hdr.len - payload_bytes_read;
                    n = srl_Read(&srl, pkt_buf + payload_bytes_read, need);
                    if (n > 0) {
                        got_any = true;
                        rx_idle_ticks = 0;
                        burst_spins = 0;
                        payload_bytes_read += (uint16_t)n;
                        if (payload_bytes_read == cur_hdr.len) {
                            execute_packet();
                            reset_rx_parser();
                            if (!has_srl_device) break;
                        }
                        continue;
                    }
                } else {
                    size_t chunk_sz = oc_cfg.usb_mode ? READ_CHUNK_SIZE : 512U;
                    n = srl_Read(&srl, io_chunk, chunk_sz);
                    if (n > 0) {
                        got_any = true;
                        rx_idle_ticks = 0;
                        burst_spins = 0;
                        feed_rx_bytes(io_chunk, (uint16_t)n);
                        if (!has_srl_device) break;
                        continue;
                    }
                }

                if (n < 0) {
                    srl_Close(&srl);
                    has_srl_device = false;
                    link_active = false;
                    splash_dirty = true;
                    reset_rx_parser();
                    break;
                }
                if (rx_state != RX_MAGIC0 && ++burst_spins < 48U) {
                    continue;
                }
                break;
            }
            if (!got_any && rx_state != RX_MAGIC0) {
                if (++rx_idle_ticks >= 45000U) {
                    report_rx_error();
                    reset_rx_parser();
                }
            }

            if (keys_changed) {
                if (send_input_packet()) {
                    memcpy(kb_prev, kb_curr, sizeof(kb_prev));
                    idle_ticks = 0;
                    usb_HandleEvents();
                }
            } else if (++idle_ticks >= 6000U) {
                send_input_packet();
                idle_ticks = 0;
            }
        } else {
            memcpy(kb_prev, kb_curr, sizeof(kb_prev));
        }
    }

    if (has_srl_device) {
        srl_Close(&srl);
    }
    restore_oc_timing();
    usb_Cleanup();
    kb_Reset();
    gfx_End();
    return 0;
}
