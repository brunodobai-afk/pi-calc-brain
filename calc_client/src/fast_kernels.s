; Pi-Brain v3.0 - Hand-Tuned eZ80 ADL Assembly Blit Kernels
; Eliminates ez80-clang stack spills in inner pixel expansion loops.
; Calling convention (ez80 ADL=1):
;   - Arguments start at SP + 3 (3 bytes each)
;   - IX must be preserved; A, BC, DE, HL, IY are caller-saved.

	.assume	adl=1

	.section	.text._asm_row_3to4,"ax",@progbits
	.global	_asm_row_3to4
	.type	_asm_row_3to4,@function
_asm_row_3to4:
	ld	iy, 0
	add	iy, sp
	ld	de, (iy + 3)		; dst (320-wide LCD scanline)
	ld	hl, (iy + 6)		; src (240-wide pixels)
	ld	b, (iy + 9)		; groups (1..80, 3 px -> 4 px each)
	inc	b
	dec	b
	ret	z
.L3to4_loop:
	ld	a, (hl)
	inc	hl
	ld	(de), a			; dst[0] = p0
	inc	de
	ld	a, (hl)
	inc	hl
	ld	(de), a			; dst[1] = p1
	inc	de
	ld	(de), a			; dst[2] = p1
	inc	de
	ld	a, (hl)
	inc	hl
	ld	(de), a			; dst[3] = p2
	inc	de
	djnz	.L3to4_loop
	ret

	.section	.text._asm_row_1to2,"ax",@progbits
	.global	_asm_row_1to2
	.type	_asm_row_1to2,@function
_asm_row_1to2:
	ld	iy, 0
	add	iy, sp
	ld	de, (iy + 3)		; dst (320-wide LCD scanline)
	ld	hl, (iy + 6)		; src (160-wide pixels)
	ld	b, (iy + 9)		; w (1..160 pixels -> 2x each)
	inc	b
	dec	b
	ret	z
.L1to2_loop:
	ld	a, (hl)
	inc	hl
	ld	(de), a			; dst[0] = p
	inc	de
	ld	(de), a			; dst[1] = p
	inc	de
	djnz	.L1to2_loop
	ret

	.section	.text._asm_row_3to5,"ax",@progbits
	.global	_asm_row_3to5
	.type	_asm_row_3to5,@function
_asm_row_3to5:
	ld	iy, 0
	add	iy, sp
	ld	de, (iy + 3)		; dst (320-wide LCD scanline)
	ld	hl, (iy + 6)		; src (192-wide pixels)
	ld	b, (iy + 9)		; groups (1..64, 3 px -> 5 px each)
	inc	b
	dec	b
	ret	z
.L3to5_loop:
	ld	a, (hl)
	inc	hl
	ld	(de), a			; dst[0] = p0
	inc	de
	ld	(de), a			; dst[1] = p0
	inc	de
	ld	a, (hl)
	inc	hl
	ld	(de), a			; dst[2] = p1
	inc	de
	ld	a, (hl)
	inc	hl
	ld	(de), a			; dst[3] = p2
	inc	de
	ld	(de), a			; dst[4] = p2
	inc	de
	djnz	.L3to5_loop
	ret

	.section	.text._asm_row_1to4,"ax",@progbits
	.global	_asm_row_1to4
	.type	_asm_row_1to4,@function
_asm_row_1to4:
	ld	iy, 0
	add	iy, sp
	ld	de, (iy + 3)		; dst (320-wide LCD scanline)
	ld	hl, (iy + 6)		; src (80-wide pixels)
	ld	b, (iy + 9)		; w (1..80 pixels -> 4x each)
	inc	b
	dec	b
	ret	z
.L1to4_loop:
	ld	a, (hl)
	inc	hl
	ld	(de), a
	inc	de
	ld	(de), a
	inc	de
	ld	(de), a
	inc	de
	ld	(de), a
	inc	de
	djnz	.L1to4_loop
	ret

	.section	.text._asm_row_1to5,"ax",@progbits
	.global	_asm_row_1to5
	.type	_asm_row_1to5,@function
_asm_row_1to5:
	ld	iy, 0
	add	iy, sp
	ld	de, (iy + 3)		; dst (320-wide LCD scanline)
	ld	hl, (iy + 6)		; src (64-wide pixels)
	ld	b, (iy + 9)		; w (1..64 pixels -> 5x each)
	inc	b
	dec	b
	ret	z
.L1to5_loop:
	ld	a, (hl)
	inc	hl
	ld	(de), a
	inc	de
	ld	(de), a
	inc	de
	ld	(de), a
	inc	de
	ld	(de), a
	inc	de
	ld	(de), a
	inc	de
	djnz	.L1to5_loop
	ret

	.section	.text._asm_row_2to5,"ax",@progbits
	.global	_asm_row_2to5
	.type	_asm_row_2to5,@function
_asm_row_2to5:
	ld	iy, 0
	add	iy, sp
	ld	de, (iy + 3)		; dst (320-wide LCD scanline)
	ld	hl, (iy + 6)		; src (128-wide pixels)
	ld	b, (iy + 9)		; groups (1..64, 2 px -> 5 px each)
	inc	b
	dec	b
	ret	z
.L2to5_loop:
	ld	a, (hl)
	inc	hl
	ld	(de), a			; dst[0] = p0
	inc	de
	ld	(de), a			; dst[1] = p0
	inc	de
	ld	(de), a			; dst[2] = p0
	inc	de
	ld	a, (hl)
	inc	hl
	ld	(de), a			; dst[3] = p1
	inc	de
	ld	(de), a			; dst[4] = p1
	inc	de
	djnz	.L2to5_loop
	ret

	.section	.text._asm_row_3to10,"ax",@progbits
	.global	_asm_row_3to10
	.type	_asm_row_3to10,@function
_asm_row_3to10:
	ld	iy, 0
	add	iy, sp
	ld	de, (iy + 3)		; dst (320-wide LCD scanline)
	ld	hl, (iy + 6)		; src (96-wide pixels)
	ld	b, (iy + 9)		; groups (1..32, 3 px -> 10 px each)
	inc	b
	dec	b
	ret	z
.L3to10_loop:
	ld	a, (hl)
	inc	hl
	ld	(de), a			; dst[0..2] = p0
	inc	de
	ld	(de), a
	inc	de
	ld	(de), a
	inc	de
	ld	a, (hl)
	inc	hl
	ld	(de), a			; dst[3..6] = p1
	inc	de
	ld	(de), a
	inc	de
	ld	(de), a
	inc	de
	ld	(de), a
	inc	de
	ld	a, (hl)
	inc	hl
	ld	(de), a			; dst[7..9] = p2
	inc	de
	ld	(de), a
	inc	de
	ld	(de), a
	inc	de
	djnz	.L3to10_loop
	ret
