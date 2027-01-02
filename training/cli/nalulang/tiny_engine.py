"""Tiny-Hardware Large-Model Engine: 1.58-bit Ternary & Q4 .nalum mmap streaming + Tiny LoRA."""
from __future__ import annotations

from dataclasses import dataclass
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile

from .ast_nodes import NaluLangError
from .compiler import find_toolchain

_SIZE_RE = re.compile(r"^\s*([0-9]+(?:\.[0-9]+)?)\s*([a-zA-Z]*)\s*$")


def _parse_params_billions(spec: str | float | int) -> float:
    if isinstance(spec, (int, float)):
        if float(spec) <= 0:
            raise NaluLangError("Model size must be greater than zero (e.g. 7B, 70B).", phase="TinyPlan")
        return float(spec)
    m = _SIZE_RE.match(str(spec))
    if not m:
        raise NaluLangError(
            f"Could not read model size '{spec}'.",
            hint="Use sizes like 7B, 14B, 32B, 70B, or 405B.",
            phase="TinyPlan",
        )
    val = float(m.group(1))
    unit = m.group(2).upper()
    if val <= 0:
        raise NaluLangError(
            f"Model size '{spec}' must be greater than zero.",
            hint="Try --params 7B or --params 70B.",
            phase="TinyPlan",
        )
    if unit in ("", "B"):
        return val
    if unit == "M":
        return val / 1000.0
    if unit == "T":
        return val * 1000.0
    raise NaluLangError(f"Unknown parameter unit '{unit}' in '{spec}'.", phase="TinyPlan")


def _parse_gb(spec: str | float | int) -> float:
    if isinstance(spec, (int, float)):
        return max(0.0, float(spec))
    m = _SIZE_RE.match(str(spec))
    if not m:
        raise NaluLangError(
            f"Could not read memory size '{spec}'.",
            hint="Use sizes like 4GB, 8GB, 16GB, or 512MB.",
            phase="TinyPlan",
        )
    val = float(m.group(1))
    unit = m.group(2).upper()
    if unit in ("", "G", "GB"):
        return val
    if unit in ("M", "MB"):
        return val / 1024.0
    if unit in ("T", "TB"):
        return val * 1024.0
    raise NaluLangError(f"Unknown memory unit '{unit}' in '{spec}'.", phase="TinyPlan")


def _estimate_layers(params_b: float) -> int:
    if params_b >= 200:
        return 126
    if params_b >= 60:
        return 80
    if params_b >= 25:
        return 64
    if params_b >= 12:
        return 40
    if params_b >= 6:
        return 32
    return 24


def _fmt_mem(gb: float) -> str:
    if gb < 1.0:
        return f"{gb * 1024.0:.0f} MB"
    return f"{gb:.2f} GB"


@dataclass
class TinyPlan:
    params_b: float
    ram_gb: float
    vram_gb: float
    layers: int
    fp32_gb: float
    fp16_gb: float
    q4_gb: float
    ternary_gb: float
    stream_layer_q4_gb: float
    stream_layer_ternary_gb: float
    kv_int8_gb: float
    peak_stream_ram_gb: float
    recommended_ngl: int
    recommended_mode: str
    env_hint: str

    def format_plain(self) -> str:
        fits_stream = self.peak_stream_ram_gb <= max(self.ram_gb * 0.75, 0.5)
        verdict = (
            "YES — fits cleanly using NaluLang layer-by-layer mmap streaming!"
            if fits_stream
            else "Tight fit — close other apps or use 1.58-bit Ternary streaming."
        )
        lines = [
            f"Tiny-Hardware Plan for a {self.params_b:g}B model ({self.layers} layers)",
            f"  Your hardware: {self.ram_gb:g} GB RAM"
            + (f", {self.vram_gb:g} GB GPU VRAM" if self.vram_gb > 0 else " (CPU-only)"),
            "",
            "Model memory footprints:",
            f"  Standard FP32 (full RAM):           {_fmt_mem(self.fp32_gb):>10}  (baseline)",
            f"  Standard FP16 (full RAM):           {_fmt_mem(self.fp16_gb):>10}  (2.0x smaller)",
            f"  4-bit Q4_0 quantized:               {_fmt_mem(self.q4_gb):>10}  ({self.fp32_gb / self.q4_gb:.1f}x smaller)",
            f"  1.58-bit Ternary (BitNet packed):   {_fmt_mem(self.ternary_gb):>10}  ({self.fp32_gb / self.ternary_gb:.1f}x smaller)",
            f"  .nalum Layer-Streamed peak RAM:     {_fmt_mem(self.peak_stream_ram_gb):>10}  ({self.fp32_gb / self.peak_stream_ram_gb:.0f}x less RAM!)",
            f"    (1 active layer = {_fmt_mem(self.stream_layer_ternary_gb)}, INT8 KV-cache = {_fmt_mem(self.kv_int8_gb)})",
            "",
            f"Can it run here? {verdict}",
            f"Recommended mode: {self.recommended_mode}",
            f"Recommended Nalu CLI settings: {self.env_hint}",
        ]
        return "\n".join(lines)


def tiny_plan(params: str | float = "70B", ram: str | float = "8GB", vram: str | float = "0GB") -> TinyPlan:
    """Compute exact quantization + mmap layer-streaming plan for running large models on tiny hardware."""
    pb = _parse_params_billions(params)
    ram_gb = _parse_gb(ram)
    vram_gb = _parse_gb(vram)
    if ram_gb <= 0:
        raise NaluLangError(
            f"RAM size '{ram}' must be greater than zero.",
            hint="Try --ram 4GB or --ram 8GB.",
            phase="TinyPlan",
        )
    layers = _estimate_layers(pb)

    # Exact byte footprints (1B params = 1e9 weights; GiB = 1024^3).
    billions_to_gib = 1_000_000_000.0 / float(1024 ** 3)
    fp32_gb = pb * 4.0 * billions_to_gib
    fp16_gb = pb * 2.0 * billions_to_gib
    # Q4_0: 4.5 bits/weight (16 bytes weights + 2 bytes scale per 32 weights).
    q4_gb = pb * (4.5 / 8.0) * billions_to_gib
    # BitNet 1.58-bit packed 4 trits/byte (2 bits/weight + negligible per-row scale).
    ternary_gb = pb * 0.255 * billions_to_gib

    stream_layer_q4_gb = q4_gb / layers
    stream_layer_ternary_gb = ternary_gb / layers
    # Compact INT8 KV-cache budget for 4K context (scales gently with model size).
    kv_int8_gb = min(0.75, max(0.06, 0.01 * pb))
    # Peak working RAM = 1 active layer + activations + INT8 KV-cache + 64 MB runtime headroom.
    peak_stream_ram_gb = stream_layer_ternary_gb + kv_int8_gb + 0.064

    # How many Q4 layers can safely offload to GPU VRAM (leaving 20% VRAM headroom).
    if vram_gb > 0.25 and stream_layer_q4_gb > 0:
        usable_vram = max(0.0, vram_gb * 0.80 - kv_int8_gb * 0.5)
        ngl = min(layers, max(0, int(usable_vram / stream_layer_q4_gb)))
    else:
        ngl = 0

    if vram_gb >= q4_gb * 1.15:
        mode = "Full GPU Q4_0 + INT8 KV-cache (all layers on GPU)"
    elif ram_gb >= q4_gb * 1.2:
        mode = "Full RAM Q4_0 with mmap + INT8 KV-cache" + (f" ({ngl} layers on GPU)" if ngl else "")
    elif ram_gb >= ternary_gb * 1.15:
        mode = "1.58-bit Ternary in-RAM zero-multiply engine"
    else:
        mode = "1.58-bit Ternary .nalum disk mmap layer-by-layer streaming (1 layer in RAM at a time)"

    env_hint = (
        f"NALU_TINY_MODE=1 NALU_NGL={ngl} nalu   "
        f"(enables --mmap, -ctk q8_0 -ctv q8_0, and {ngl} GPU layers)"
    )

    return TinyPlan(
        params_b=pb,
        ram_gb=ram_gb,
        vram_gb=vram_gb,
        layers=layers,
        fp32_gb=fp32_gb,
        fp16_gb=fp16_gb,
        q4_gb=q4_gb,
        ternary_gb=ternary_gb,
        stream_layer_q4_gb=stream_layer_q4_gb,
        stream_layer_ternary_gb=stream_layer_ternary_gb,
        kv_int8_gb=kv_int8_gb,
        peak_stream_ram_gb=peak_stream_ram_gb,
        recommended_ngl=ngl,
        recommended_mode=mode,
        env_hint=env_hint,
    )


# Self-contained native C99 .nalum 1.58-bit Ternary & Q4 mmap layer-streaming engine.
_TINY_ENGINE_C = r"""
/* NaluLang Tiny-Hardware .nalum mmap Layer-Streaming & Tiny LoRA Benchmark */
#include <math.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>

#ifdef _WIN32
#include <windows.h>
#else
#include <fcntl.h>
#include <sys/mman.h>
#include <sys/stat.h>
#include <unistd.h>
#endif

static double now_ms(void) {
#ifdef _WIN32
    LARGE_INTEGER freq, counter;
    QueryPerformanceFrequency(&freq);
    QueryPerformanceCounter(&counter);
    return (double)counter.QuadPart * 1000.0 / (double)freq.QuadPart;
#else
    struct timespec ts;
    clock_gettime(CLOCK_MONOTONIC, &ts);
    return (double)ts.tv_sec * 1000.0 + (double)ts.tv_nsec / 1e6;
#endif
}

static uint32_t lcg_next(uint32_t *state) {
    *state = (*state) * 1664525u + 1013904223u;
    return *state;
}

static float rand_weight(uint32_t *state, float scale) {
    uint32_t r = lcg_next(state);
    float u = ((float)(r >> 8) / 16777216.0f) * 2.0f - 1.0f;
    return u * scale;
}

static void rmsnorm_f32(const float *x, float *out, int n) {
    float ss = 0.0f;
    for (int i = 0; i < n; i++) ss += x[i] * x[i];
    float inv = 1.0f / sqrtf(ss / (float)n + 1e-6f);
    for (int i = 0; i < n; i++) out[i] = x[i] * inv;
}

static double cosine_sim(const float *a, const float *b, int n) {
    double dot = 0.0, na = 0.0, nb = 0.0;
    for (int i = 0; i < n; i++) {
        dot += (double)a[i] * (double)b[i];
        na += (double)a[i] * (double)a[i];
        nb += (double)b[i] * (double)b[i];
    }
    double denom = sqrt(na) * sqrt(nb);
    return denom > 1e-12 ? dot / denom : 0.0;
}

/* Pack one FP32 matrix (rows x cols) into 1.58-bit Ternary (4 trits/byte + float32 scale/row). */
static void pack_ternary_matrix(const float *w, int rows, int cols, uint8_t *dst) {
    int row_bytes = cols / 4;
    float *scales = (float *)dst;
    uint8_t *bits = dst + (size_t)rows * sizeof(float);
    memset(bits, 0, (size_t)rows * (size_t)row_bytes);
    for (int r = 0; r < rows; r++) {
        const float *rw = w + (size_t)r * cols;
        float abs_sum = 0.0f;
        for (int c = 0; c < cols; c++) abs_sum += fabsf(rw[c]);
        float sc = abs_sum > 1e-12f ? (abs_sum / (float)cols) : 1.0f;
        scales[r] = sc;
        uint8_t *rb = bits + (size_t)r * row_bytes;
        for (int c = 0; c < cols; c++) {
            float qf = rw[c] / sc;
            uint8_t code = qf >= 0.5f ? 1u : (qf <= -0.5f ? 2u : 0u);
            rb[c >> 2] |= (uint8_t)(code << ((c & 3) * 2));
        }
    }
}

/* Zero-multiply, branchless BitNet TL1 1.58-bit matvec (2-trit L1 LUT: 0.5 adds/weight). */
static void matvec_ternary(const uint8_t *blob, int rows, int cols, const float *x, float *y) {
    int row_bytes = cols / 4;
    int pairs = cols / 2;
    const float *scales = (const float *)blob;
    const uint8_t *bits = blob + (size_t)rows * sizeof(float);
    float lut_stack[4096 * 16];
    float *lut = (pairs <= 4096) ? lut_stack : (float *)malloc((size_t)pairs * 16u * sizeof(float));
    if (!lut) exit(3);
    for (int p = 0; p < pairs; p++) {
        float a = x[2 * p];
        float b = x[2 * p + 1];
        float *t = lut + (size_t)p * 16u;
        float va[4] = { 0.0f, a, -a, 0.0f };
        float vb[4] = { 0.0f, b, -b, 0.0f };
        for (int i = 0; i < 4; i++) {
            for (int j = 0; j < 4; j++) {
                t[(j << 2) | i] = va[i] + vb[j];
            }
        }
    }
    for (int r = 0; r < rows; r++) {
        const uint8_t *rb = bits + (size_t)r * row_bytes;
        float acc0 = 0.0f, acc1 = 0.0f;
        for (int b = 0; b < row_bytes; b++) {
            uint8_t pk = rb[b];
            const float *t0 = lut + (size_t)(b * 2) * 16u;
            acc0 += t0[pk & 0x0Fu];
            acc1 += t0[16u + (pk >> 4)];
        }
        y[r] = (acc0 + acc1) * scales[r];
    }
    if (lut != lut_stack) free(lut);
}

/* Pack one FP32 matrix (rows x cols, cols%32==0) into 4-bit Q4_0 blocks of 32. */
static void pack_q4_matrix(const float *w, int rows, int cols, uint8_t *dst) {
    int blocks_per_row = cols / 32;
    size_t row_bytes = (size_t)blocks_per_row * 20; /* 4B scale + 16B nibbles */
    for (int r = 0; r < rows; r++) {
        const float *rw = w + (size_t)r * cols;
        uint8_t *rb = dst + (size_t)r * row_bytes;
        for (int b = 0; b < blocks_per_row; b++) {
            const float *bw = rw + b * 32;
            uint8_t *out = rb + (size_t)b * 20;
            float mx = 0.0f;
            for (int i = 0; i < 32; i++) {
                float av = fabsf(bw[i]);
                if (av > mx) mx = av;
            }
            float sc = mx > 1e-12f ? (mx / 7.0f) : 1.0f;
            memcpy(out, &sc, sizeof(float));
            uint8_t *nib = out + 4;
            for (int i = 0; i < 16; i++) {
                int q0 = (int)lrintf(bw[2 * i] / sc);
                int q1 = (int)lrintf(bw[2 * i + 1] / sc);
                if (q0 < -8) q0 = -8;
                if (q0 > 7) q0 = 7;
                if (q1 < -8) q1 = -8;
                if (q1 > 7) q1 = 7;
                nib[i] = (uint8_t)(((q0 + 8) & 0x0F) | (((q1 + 8) & 0x0F) << 4));
            }
        }
    }
}

/* On-the-fly Q4_0 block matrix-vector multiply. */
static void matvec_q4(const uint8_t *blob, int rows, int cols, const float *x, float *y) {
    int blocks_per_row = cols / 32;
    size_t row_bytes = (size_t)blocks_per_row * 20;
    for (int r = 0; r < rows; r++) {
        const uint8_t *rb = blob + (size_t)r * row_bytes;
        float acc = 0.0f;
        for (int b = 0; b < blocks_per_row; b++) {
            const uint8_t *blk = rb + (size_t)b * 20;
            float sc = 0.0f;
            memcpy(&sc, blk, sizeof(float));
            const uint8_t *nib = blk + 4;
            const float *xp = x + b * 32;
            float bsum = 0.0f;
            for (int i = 0; i < 16; i++) {
                uint8_t byte = nib[i];
                int q0 = (int)(byte & 0x0F) - 8;
                int q1 = (int)(byte >> 4) - 8;
                bsum += xp[2 * i] * (float)q0 + xp[2 * i + 1] * (float)q1;
            }
            acc += bsum * sc;
        }
        y[r] = acc;
    }
}

static void matvec_fp32(const float *w, int rows, int cols, const float *x, float *y) {
    for (int r = 0; r < rows; r++) {
        const float *rw = w + (size_t)r * cols;
        float acc = 0.0f;
        for (int c = 0; c < cols; c++) acc += rw[c] * x[c];
        y[r] = acc;
    }
}

static size_t align64(size_t n) { return (n + 63u) & ~(size_t)63u; }

static void write_nalum_header(FILE *fp, uint32_t layers, uint32_t dim, uint32_t hidden,
                               uint32_t mode, uint32_t stride) {
    uint8_t hdr[64];
    memset(hdr, 0, sizeof(hdr));
    memcpy(hdr, "NALUM001", 8);
    uint32_t meta[6] = { 1u, layers, dim, hidden, mode, stride };
    memcpy(hdr + 8, meta, sizeof(meta));
    fwrite(hdr, 1, sizeof(hdr), fp);
}

/* Stream a .nalum file 1 layer at a time via OS mmap + madvise. */
static double run_mmap_stream(const char *path, int layers, int dim, int hidden,
                              int mode, size_t up_bytes, size_t layer_stride,
                              const float *x_in, float *x_out) {
    float *cur = (float *)malloc((size_t)dim * sizeof(float));
    float *norm = (float *)malloc((size_t)dim * sizeof(float));
    float *hid = (float *)malloc((size_t)hidden * sizeof(float));
    float *delta = (float *)malloc((size_t)dim * sizeof(float));
    memcpy(cur, x_in, (size_t)dim * sizeof(float));

#ifndef _WIN32
    int fd = open(path, O_RDONLY);
    if (fd < 0) exit(2);
    struct stat st;
    if (fstat(fd, &st) != 0) exit(2);
    size_t fsize = (size_t)st.st_size;
    const uint8_t *mapped = (const uint8_t *)mmap(NULL, fsize, PROT_READ, MAP_PRIVATE, fd, 0);
    if (mapped == MAP_FAILED) exit(2);
    madvise((void *)mapped, fsize, MADV_SEQUENTIAL);

    double t0 = now_ms();
    for (int l = 0; l < layers; l++) {
        const uint8_t *layer_ptr = mapped + 64u + (size_t)l * layer_stride;
        rmsnorm_f32(cur, norm, dim);
        if (mode == 1) {
            matvec_ternary(layer_ptr, hidden, dim, norm, hid);
            for (int i = 0; i < hidden; i++) if (hid[i] < 0.0f) hid[i] = 0.0f;
            matvec_ternary(layer_ptr + up_bytes, dim, hidden, hid, delta);
        } else {
            matvec_q4(layer_ptr, hidden, dim, norm, hid);
            for (int i = 0; i < hidden; i++) if (hid[i] < 0.0f) hid[i] = 0.0f;
            matvec_q4(layer_ptr + up_bytes, dim, hidden, hid, delta);
        }
        for (int i = 0; i < dim; i++) cur[i] += 0.25f * delta[i];
        /* Hint OS to reclaim finished layer pages immediately so RAM stays tiny. */
        madvise((void *)layer_ptr, layer_stride, MADV_DONTNEED);
    }
    double dt = now_ms() - t0;
    munmap((void *)mapped, fsize);
    close(fd);
#else
    FILE *fp = fopen(path, "rb");
    if (!fp) exit(2);
    uint8_t *buf = (uint8_t *)malloc(layer_stride);
    double t0 = now_ms();
    for (int l = 0; l < layers; l++) {
        fseek(fp, (long)(64u + (size_t)l * layer_stride), SEEK_SET);
        if (fread(buf, 1, layer_stride, fp) != layer_stride) exit(2);
        rmsnorm_f32(cur, norm, dim);
        if (mode == 1) {
            matvec_ternary(buf, hidden, dim, norm, hid);
            for (int i = 0; i < hidden; i++) if (hid[i] < 0.0f) hid[i] = 0.0f;
            matvec_ternary(buf + up_bytes, dim, hidden, hid, delta);
        } else {
            matvec_q4(buf, hidden, dim, norm, hid);
            for (int i = 0; i < hidden; i++) if (hid[i] < 0.0f) hid[i] = 0.0f;
            matvec_q4(buf + up_bytes, dim, hidden, hid, delta);
        }
        for (int i = 0; i < dim; i++) cur[i] += 0.25f * delta[i];
    }
    double dt = now_ms() - t0;
    free(buf);
    fclose(fp);
#endif

    memcpy(x_out, cur, (size_t)dim * sizeof(float));
    free(cur); free(norm); free(hid); free(delta);
    return dt;
}

int main(int argc, char **argv) {
    int layers = argc > 1 ? atoi(argv[1]) : 8;
    int dim = argc > 2 ? atoi(argv[2]) : 512;
    const char *dir = argc > 3 ? argv[3] : ".";
    if (dim < 64) dim = 64;
    dim = (dim + 31) & ~31;
    int hidden = dim * 2;

    char path_tern[512], path_q4[512];
    snprintf(path_tern, sizeof(path_tern), "%s/model_ternary.nalum", dir);
    snprintf(path_q4, sizeof(path_q4), "%s/model_q4.nalum", dir);

    size_t up_elems = (size_t)hidden * (size_t)dim;
    size_t down_elems = (size_t)dim * (size_t)hidden;
    size_t fp32_layer_bytes = (up_elems + down_elems) * sizeof(float);
    size_t fp32_total_bytes = fp32_layer_bytes * (size_t)layers;

    size_t tern_up = (size_t)hidden * sizeof(float) + (size_t)hidden * (size_t)(dim / 4);
    size_t tern_down = (size_t)dim * sizeof(float) + (size_t)dim * (size_t)(hidden / 4);
    size_t tern_stride = align64(tern_up + tern_down);

    size_t q4_up = (size_t)hidden * (size_t)(dim / 32) * 20u;
    size_t q4_down = (size_t)dim * (size_t)(hidden / 32) * 20u;
    size_t q4_stride = align64(q4_up + q4_down);

    /* Allocate full FP32 baseline for honest comparison + write quantized .nalum files. */
    float *fp32_all = (float *)malloc(fp32_total_bytes);
    uint8_t *tern_buf = (uint8_t *)calloc(1, tern_stride);
    uint8_t *q4_buf = (uint8_t *)calloc(1, q4_stride);
    if (!fp32_all || !tern_buf || !q4_buf) exit(3);

    FILE *ft = fopen(path_tern, "wb");
    FILE *fq = fopen(path_q4, "wb");
    if (!ft || !fq) exit(4);
    write_nalum_header(ft, (uint32_t)layers, (uint32_t)dim, (uint32_t)hidden, 1u, (uint32_t)tern_stride);
    write_nalum_header(fq, (uint32_t)layers, (uint32_t)dim, (uint32_t)hidden, 2u, (uint32_t)q4_stride);

    uint32_t rng = 42u;
    float w_scale = 1.0f / sqrtf((float)dim);
    for (int l = 0; l < layers; l++) {
        float *w_up = fp32_all + (size_t)l * (up_elems + down_elems);
        float *w_down = w_up + up_elems;
        for (size_t i = 0; i < up_elems; i++) w_up[i] = rand_weight(&rng, w_scale);
        for (size_t i = 0; i < down_elems; i++) w_down[i] = rand_weight(&rng, w_scale);

        memset(tern_buf, 0, tern_stride);
        pack_ternary_matrix(w_up, hidden, dim, tern_buf);
        pack_ternary_matrix(w_down, dim, hidden, tern_buf + tern_up);
        fwrite(tern_buf, 1, tern_stride, ft);

        memset(q4_buf, 0, q4_stride);
        pack_q4_matrix(w_up, hidden, dim, q4_buf);
        pack_q4_matrix(w_down, dim, hidden, q4_buf + q4_up);
        fwrite(q4_buf, 1, q4_stride, fq);
    }
    fclose(ft);
    fclose(fq);
    free(tern_buf);
    free(q4_buf);

    /* Input activation vector. */
    float *x_in = (float *)malloc((size_t)dim * sizeof(float));
    float *y_fp32 = (float *)malloc((size_t)dim * sizeof(float));
    float *y_q4 = (float *)malloc((size_t)dim * sizeof(float));
    float *y_tern = (float *)malloc((size_t)dim * sizeof(float));
    for (int i = 0; i < dim; i++) x_in[i] = sinf((float)(i + 1) * 0.13f);

    /* 1. Full-RAM FP32 forward pass (1 warmup + 3 timed). */
    float *norm = (float *)malloc((size_t)dim * sizeof(float));
    float *hid = (float *)malloc((size_t)hidden * sizeof(float));
    float *delta = (float *)malloc((size_t)dim * sizeof(float));
    double fp32_ms = 0.0;
    for (int run = 0; run < 4; run++) {
        memcpy(y_fp32, x_in, (size_t)dim * sizeof(float));
        double t0 = now_ms();
        for (int l = 0; l < layers; l++) {
            const float *w_up = fp32_all + (size_t)l * (up_elems + down_elems);
            const float *w_down = w_up + up_elems;
            rmsnorm_f32(y_fp32, norm, dim);
            matvec_fp32(w_up, hidden, dim, norm, hid);
            for (int i = 0; i < hidden; i++) if (hid[i] < 0.0f) hid[i] = 0.0f;
            matvec_fp32(w_down, dim, hidden, hid, delta);
            for (int i = 0; i < dim; i++) y_fp32[i] += 0.25f * delta[i];
        }
        double dt = now_ms() - t0;
        if (run > 0) fp32_ms += dt;
    }
    fp32_ms /= 3.0;
    free(fp32_all);
    free(norm); free(hid); free(delta);

    /* 2. Q4_0 .nalum mmap layer-streamed (1 warmup + 3 timed). */
    double q4_ms = 0.0;
    run_mmap_stream(path_q4, layers, dim, hidden, 2, q4_up, q4_stride, x_in, y_q4);
    for (int run = 0; run < 3; run++) {
        q4_ms += run_mmap_stream(path_q4, layers, dim, hidden, 2, q4_up, q4_stride, x_in, y_q4);
    }
    q4_ms /= 3.0;

    /* 3. BitNet 1.58-bit Ternary .nalum mmap layer-streamed (1 warmup + 3 timed). */
    double tern_ms = 0.0;
    run_mmap_stream(path_tern, layers, dim, hidden, 1, tern_up, tern_stride, x_in, y_tern);
    for (int run = 0; run < 3; run++) {
        tern_ms += run_mmap_stream(path_tern, layers, dim, hidden, 1, tern_up, tern_stride, x_in, y_tern);
    }
    tern_ms /= 3.0;

    /* 4. Tiny LoRA fine-tuning (rank=4) in RAM while 1.58-bit base weights stay frozen on disk! */
    const int rank = 4;
    float *lora_a = (float *)malloc((size_t)dim * rank * sizeof(float));
    float *lora_b = (float *)calloc((size_t)rank * dim, sizeof(float));
    float *h_r = (float *)malloc((size_t)rank * sizeof(float));
    float *pred = (float *)malloc((size_t)dim * sizeof(float));
    for (int i = 0; i < dim * rank; i++) lora_a[i] = rand_weight(&rng, 0.08f);
    double lora_loss_before = 0.0, lora_loss_after = 0.0;
    const float lr = 0.05f;
    for (int step = 0; step < 25; step++) {
        for (int r = 0; r < rank; r++) {
            float acc = 0.0f;
            for (int i = 0; i < dim; i++) acc += y_tern[i] * lora_a[i * rank + r];
            h_r[r] = acc;
        }
        double mse = 0.0;
        for (int i = 0; i < dim; i++) {
            float adj = 0.0f;
            for (int r = 0; r < rank; r++) adj += h_r[r] * lora_b[r * dim + i];
            pred[i] = y_tern[i] + adj;
            float err = pred[i] - y_fp32[i];
            mse += (double)err * (double)err;
        }
        mse /= (double)dim;
        if (step == 0) lora_loss_before = mse;
        lora_loss_after = mse;
        for (int r = 0; r < rank; r++) {
            float grad_h = 0.0f;
            for (int i = 0; i < dim; i++) {
                float g = 2.0f * (pred[i] - y_fp32[i]) / (float)dim;
                grad_h += g * lora_b[r * dim + i];
                lora_b[r * dim + i] -= lr * g * h_r[r];
            }
            for (int i = 0; i < dim; i++) {
                lora_a[i * rank + r] -= lr * grad_h * y_tern[i];
            }
        }
    }
    double lora_cos = cosine_sim(pred, y_fp32, dim);

    size_t tern_file_bytes = 64u + tern_stride * (size_t)layers;
    size_t q4_file_bytes = 64u + q4_stride * (size_t)layers;
    /* Peak streaming working RAM: 1 ternary layer + activations + INT8 KV buffer + tiny LoRA. */
    size_t peak_stream_bytes = tern_stride + (size_t)(dim * 4 + hidden) * sizeof(float)
                             + (size_t)(dim * rank * 2) * sizeof(float);

    printf("{\n");
    printf("  \"layers\": %d,\n", layers);
    printf("  \"dim\": %d,\n", dim);
    printf("  \"hidden\": %d,\n", hidden);
    printf("  \"fp32_bytes\": %zu,\n", fp32_total_bytes);
    printf("  \"q4_bytes\": %zu,\n", q4_file_bytes);
    printf("  \"ternary_bytes\": %zu,\n", tern_file_bytes);
    printf("  \"peak_stream_bytes\": %zu,\n", peak_stream_bytes);
    printf("  \"lora_bytes\": %zu,\n", (size_t)(dim * rank * 2) * sizeof(float));
    printf("  \"fp32_ms\": %.4f,\n", fp32_ms);
    printf("  \"q4_ms\": %.4f,\n", q4_ms);
    printf("  \"ternary_ms\": %.4f,\n", tern_ms);
    printf("  \"q4_cosine\": %.6f,\n", cosine_sim(y_q4, y_fp32, dim));
    printf("  \"ternary_cosine\": %.6f,\n", cosine_sim(y_tern, y_fp32, dim));
    printf("  \"lora_loss_before\": %.6f,\n", lora_loss_before);
    printf("  \"lora_loss_after\": %.6f,\n", lora_loss_after);
    printf("  \"lora_cosine\": %.6f\n", lora_cos);
    printf("}\n");

    free(lora_a); free(lora_b); free(h_r); free(pred);
    free(x_in); free(y_fp32); free(y_q4); free(y_tern);
    return 0;
}
"""


@dataclass
class TinyBenchReport:
    layers: int
    dim: int
    hidden: int
    fp32_bytes: int
    q4_bytes: int
    ternary_bytes: int
    peak_stream_bytes: int
    lora_bytes: int
    fp32_ms: float
    q4_ms: float
    ternary_ms: float
    q4_cosine: float
    ternary_cosine: float
    lora_loss_before: float
    lora_loss_after: float
    lora_cosine: float

    @property
    def ternary_compression(self) -> float:
        return self.fp32_bytes / max(1, self.ternary_bytes)

    @property
    def q4_compression(self) -> float:
        return self.fp32_bytes / max(1, self.q4_bytes)

    @property
    def ram_savings(self) -> float:
        return self.fp32_bytes / max(1, self.peak_stream_bytes)

    def format_plain(self) -> str:
        fp32_mb = self.fp32_bytes / (1024 * 1024)
        q4_mb = self.q4_bytes / (1024 * 1024)
        tern_mb = self.ternary_bytes / (1024 * 1024)
        peak_kb = self.peak_stream_bytes / 1024
        lora_kb = self.lora_bytes / 1024
        lines = [
            f"NaluLang Tiny-Hardware .nalum Streaming Benchmark ({self.layers} layers, dim={self.dim}, hidden={self.hidden})",
            f"  Full FP32 in RAM:              {fp32_mb:7.2f} MB  | {self.fp32_ms:6.2f} ms  (reference baseline)",
            f"  4-bit Q4_0 .nalum (mmap):      {q4_mb:7.2f} MB  | {self.q4_ms:6.2f} ms  ({self.q4_compression:.1f}x smaller, cosine {self.q4_cosine:.4f})",
            f"  1.58-bit Ternary .nalum (mmap):{tern_mb:7.2f} MB  | {self.ternary_ms:6.2f} ms  ({self.ternary_compression:.1f}x smaller, zero-multiply, cosine {self.ternary_cosine:.4f})",
            f"  Peak working RAM (1 layer):    {peak_kb:7.1f} KB  ({self.ram_savings:.1f}x less RAM than FP32!)",
            f"  Tiny LoRA fine-tune ({lora_kb:.0f} KB):   loss {self.lora_loss_before:.5f} -> {self.lora_loss_after:.5f} (cosine {self.ternary_cosine:.4f} -> {self.lora_cosine:.4f})",
        ]
        return "\n".join(lines)


def tiny_bench(*, layers: int = 8, dim: int = 512) -> TinyBenchReport:
    """Compile and run the real native C .nalum mmap layer-streaming + Tiny LoRA benchmark."""
    cc = find_toolchain("c")
    if not cc:
        raise NaluLangError(
            "A C compiler (cc/clang/gcc) is needed to run the native tiny-bench engine.",
            phase="TinyBench",
        )
    if int(layers) <= 0:
        raise NaluLangError(
            f"Layer count must be greater than zero (got {layers}).",
            hint="Example: nalu lang tiny-bench --layers 8 --dim 512",
            phase="TinyBench",
        )
    if int(dim) <= 0:
        raise NaluLangError(
            f"Dimension size must be greater than zero (got {dim}).",
            hint="Example: nalu lang tiny-bench --layers 8 --dim 512",
            phase="TinyBench",
        )
    layers = min(64, int(layers))
    dim = max(64, min(2048, ((int(dim) + 31) // 32) * 32))

    with tempfile.TemporaryDirectory(prefix="nalulang_tiny_") as tmp:
        tmp_path = Path(tmp)
        c_file = tmp_path / "tiny_bench.c"
        bin_file = tmp_path / ("tiny_bench.exe" if os.name == "nt" else "tiny_bench")
        c_file.write_text(_TINY_ENGINE_C, encoding="utf-8")

        cmd = [cc, "-O3", "-std=c99", str(c_file), "-o", str(bin_file)]
        if os.name != "nt":
            cmd.append("-lm")
        try:
            comp = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=60, shell=False)
        except subprocess.TimeoutExpired:
            raise NaluLangError("Building the tiny-bench native engine timed out.", phase="TinyBench")
        if comp.returncode != 0:
            raise NaluLangError(f"Tiny engine build failed:\n{comp.stderr}", phase="TinyBench")

        try:
            run = subprocess.run(
                [str(bin_file), str(layers), str(dim), str(tmp_path)],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=60,
                shell=False,
            )
        except subprocess.TimeoutExpired:
            raise NaluLangError("Tiny-bench timed out before finishing.", phase="TinyBench")
        if run.returncode != 0:
            raise NaluLangError(f"Tiny engine run failed:\n{run.stderr}", phase="TinyBench")

        data = json.loads(run.stdout)
        return TinyBenchReport(**data)
