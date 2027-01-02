"""Clean C99 and C++17 native code generator for NaluLang."""
from __future__ import annotations

from .ast_nodes import (
    AssertStmt,
    AssignStmt,
    BOOL,
    BinaryOp,
    BoolLit,
    BreakStmt,
    Call,
    CheckResult,
    ContinueStmt,
    EnumVariantExpr,
    Expr,
    ExprStmt,
    FLOAT,
    FieldAssignStmt,
    FieldExpr,
    FloatLit,
    FnDecl,
    ForStmt,
    INT,
    IfStmt,
    IndexAssignStmt,
    IndexExpr,
    IntLit,
    LetStmt,
    ListLit,
    MatchArm,
    MatchExpr,
    MatchStmt,
    PrintStmt,
    ReturnStmt,
    STR,
    Stmt,
    StoreFindExpr,
    StoreSaveStmt,
    StrLit,
    StructLit,
    TENSOR,
    TrainStmt,
    UnaryOp,
    VOID,
    Var,
    WhileStmt,
)

_C_RESERVED = frozenset({
    "auto", "case", "char", "const", "default", "do", "double", "enum",
    "extern", "float", "goto", "inline", "int", "long", "register", "restrict",
    "short", "signed", "sizeof", "static", "struct", "switch", "typedef",
    "union", "unsigned", "void", "volatile", "class", "namespace", "template",
    "new", "delete", "public", "private", "protected", "virtual", "override",
    "main",
})


def _strip_outer_parens(code: str) -> str:
    """Drop redundant outermost (...) around a single expression for clean C/C++."""
    if len(code) >= 2 and code[0] == "(" and code[-1] == ")":
        depth = 0
        for idx, ch in enumerate(code):
            if ch == "(":
                depth += 1
            elif ch == ")":
                depth -= 1
                if depth == 0 and idx < len(code) - 1:
                    return code
        return code[1:-1]
    return code


def _ident(name: str) -> str:
    return f"nalu_u_{name}" if name in _C_RESERVED else name


def _c_str(text: str) -> str:
    out: list[str] = ['"']
    for b in text.encode("utf-8"):
        if b == 0x5C:
            out.append("\\\\")
        elif b == 0x22:
            out.append('\\"')
        elif b == 0x3F:
            # Escape '?' to prevent ISO C99 trigraphs (??/, ??=, etc.).
            out.append("\\?")
        elif b == 0x0A:
            out.append("\\n")
        elif b == 0x0D:
            out.append("\\r")
        elif b == 0x09:
            out.append("\\t")
        elif 0x20 <= b <= 0x7E:
            out.append(chr(b))
        else:
            # 3-digit octal escapes never merge with following digits.
            out.append(f"\\{b:03o}")
    out.append('"')
    return "".join(out)


def _c_float(val: float) -> str:
    s = repr(float(val))
    if "." not in s and "e" not in s and "E" not in s:
        s += ".0"
    return s


_C_PRINT_HELPERS = """
#if defined(__GNUC__) || defined(__clang__)
#define NALU_FN __attribute__((unused)) static inline
#else
#define NALU_FN static inline
#endif

NALU_FN void nalu_print_f64(double v) {
    if (v == 0.0) v = 0.0;
    printf("%.6f", v);
}
NALU_FN void nalu_print_i64(int64_t v) { printf("%lld", (long long)v); }
NALU_FN void nalu_print_bool(bool v) { printf("%s", v ? "true" : "false"); }
NALU_FN void nalu_print_str(const char *s) { printf("%s", s ? s : ""); }
""".strip()

_CPP_PRINT_HELPERS = """
#if defined(__GNUC__) || defined(__clang__)
#define NALU_FN __attribute__((unused)) static inline
#else
#define NALU_FN static inline
#endif

NALU_FN void nalu_print_f64(double v) {
    if (v == 0.0) v = 0.0;
    std::printf("%.6f", v);
}
NALU_FN void nalu_print_i64(int64_t v) { std::printf("%lld", static_cast<long long>(v)); }
NALU_FN void nalu_print_bool(bool v) { std::printf("%s", v ? "true" : "false"); }
NALU_FN void nalu_print_str(const std::string &s) { std::printf("%s", s.c_str()); }
""".strip()

_C_STR_CONCAT_HELPER = """
NALU_FN char *nalu_str_concat(const char *a, const char *b) {
    size_t la = a ? strlen(a) : 0;
    size_t lb = b ? strlen(b) : 0;
    char *out = (char *)malloc(la + lb + 1);
    if (!out) exit(1);
    if (la) memcpy(out, a, la);
    if (lb) memcpy(out + la, b, lb);
    out[la + lb] = '\\0';
    return out;
}
""".strip()

_C_TENSOR_RUNTIME = """
#ifdef NALU_USE_ACCELERATE
#include <Accelerate/Accelerate.h>
#elif defined(__AVX2__) && defined(__FMA__)
#include <immintrin.h>
#elif defined(__ARM_NEON)
#include <arm_neon.h>
#endif

typedef struct {
    int64_t rows;
    int64_t cols;
    int64_t size;
    double *data;
    int qmode;       /* 0 = fp64, 1 = 1.58-bit ternary, 2 = 4-bit Q4_0 */
    double qscale;
    uint8_t *qdata;
    double *qscales;
} NaluTensor;

NALU_FN NaluTensor nalu_tensor_new(int64_t rows, int64_t cols) {
    if (rows < 0 || cols < 0) {
        fprintf(stderr, "NaluLang runtime error: tensor dimensions cannot be negative (%lldx%lld).\\n",
                (long long)rows, (long long)cols);
        exit(1);
    }
    int64_t size = rows * cols;
    double *data = (double *)calloc((size_t)(size > 0 ? size : 1), sizeof(double));
    if (!data) exit(1);
    NaluTensor t = { rows, cols, size, data, 0, 1.0, NULL, NULL };
    return t;
}

NALU_FN double nalu_t_get1(NaluTensor t, int64_t idx) {
    if (idx < 0 || idx >= t.size) {
        fprintf(stderr, "NaluLang runtime error: tensor index %lld out of bounds (len %lld).\\n",
                (long long)idx, (long long)t.size);
        exit(1);
    }
    return t.data[idx];
}

NALU_FN double nalu_t_get2(NaluTensor t, int64_t r, int64_t c) {
    if (r < 0 || r >= t.rows || c < 0 || c >= t.cols) {
        fprintf(stderr, "NaluLang runtime error: tensor index [%lld, %lld] out of bounds (%lldx%lld).\\n",
                (long long)r, (long long)c, (long long)t.rows, (long long)t.cols);
        exit(1);
    }
    return t.data[r * t.cols + c];
}

NALU_FN double *nalu_t_ptr1(NaluTensor *t, int64_t idx) {
    if (idx < 0 || idx >= t->size) {
        fprintf(stderr, "NaluLang runtime error: tensor index %lld out of bounds (len %lld).\\n",
                (long long)idx, (long long)t->size);
        exit(1);
    }
    return &t->data[idx];
}

NALU_FN double *nalu_t_ptr2(NaluTensor *t, int64_t r, int64_t c) {
    if (r < 0 || r >= t->rows || c < 0 || c >= t->cols) {
        fprintf(stderr, "NaluLang runtime error: tensor index [%lld, %lld] out of bounds (%lldx%lld).\\n",
                (long long)r, (long long)c, (long long)t->rows, (long long)t->cols);
        exit(1);
    }
    return &t->data[r * t->cols + c];
}

NALU_FN NaluTensor nalu_tensor_clone(NaluTensor src) {
    NaluTensor out = nalu_tensor_new(src.rows, src.cols);
    if (src.size > 0) memcpy(out.data, src.data, (size_t)src.size * sizeof(double));
    out.qmode = src.qmode;
    out.qscale = src.qscale;
    if (src.qmode == 1 && src.qdata) {
        size_t nb = (size_t)((src.size + 3) / 4);
        out.qdata = (uint8_t *)malloc(nb ? nb : 1);
        if (!out.qdata) exit(1);
        if (nb) memcpy(out.qdata, src.qdata, nb);
    } else if (src.qmode == 2 && src.qdata && src.qscales) {
        size_t nb = (size_t)((src.size + 1) / 2);
        size_t nblk = (size_t)((src.size + 31) / 32);
        out.qdata = (uint8_t *)malloc(nb ? nb : 1);
        out.qscales = (double *)malloc((nblk ? nblk : 1) * sizeof(double));
        if (!out.qdata || !out.qscales) exit(1);
        if (nb) memcpy(out.qdata, src.qdata, nb);
        if (nblk) memcpy(out.qscales, src.qscales, nblk * sizeof(double));
    }
    return out;
}

NALU_FN void nalu_tensor_free(NaluTensor *t) {
    if (!t) return;
    if (t->data) { free(t->data); t->data = NULL; }
    if (t->qdata) { free(t->qdata); t->qdata = NULL; }
    if (t->qscales) { free(t->qscales); t->qscales = NULL; }
}

NALU_FN void nalu_tensor_replace(NaluTensor *dst, NaluTensor src) {
    if (dst->data && dst->data != src.data) free(dst->data);
    if (dst->qdata && dst->qdata != src.qdata) free(dst->qdata);
    if (dst->qscales && dst->qscales != src.qscales) free(dst->qscales);
    *dst = src;
}

NALU_FN NaluTensor nalu_zeros(int64_t rows, int64_t cols) {
    return nalu_tensor_new(rows, cols);
}

NALU_FN NaluTensor nalu_ones(int64_t rows, int64_t cols) {
    NaluTensor t = nalu_tensor_new(rows, cols);
    for (int64_t i = 0; i < t.size; i++) t.data[i] = 1.0;
    return t;
}

NALU_FN NaluTensor nalu_from_array(int64_t rows, int64_t cols, const double *vals) {
    NaluTensor t = nalu_tensor_new(rows, cols);
    if (t.size > 0) memcpy(t.data, vals, (size_t)t.size * sizeof(double));
    return t;
}

NALU_FN double nalu_dot(NaluTensor a, NaluTensor b) {
    if (a.size != b.size) {
        fprintf(stderr, "NaluLang runtime error: dot tensor length mismatch (%lld vs %lld).\\n",
                (long long)a.size, (long long)b.size);
        exit(1);
    }
    int64_t n = a.size;
#ifdef NALU_USE_ACCELERATE
    double acc = 0.0;
    if (n > 0) vDSP_dotprD(a.data, 1, b.data, 1, &acc, (vDSP_Length)n);
    return acc;
#else
    double acc = 0.0;
    for (int64_t i = 0; i < n; i++) acc += a.data[i] * b.data[i];
    return acc;
#endif
}

NALU_FN NaluTensor nalu_matmul(NaluTensor a, NaluTensor b) {
    if (b.rows == 1 && b.cols == a.cols) {
        NaluTensor out = nalu_tensor_new(1, a.rows);
#ifdef NALU_USE_ACCELERATE
        if (a.rows > 0 && a.cols > 0) {
            cblas_dgemv(CblasRowMajor, CblasNoTrans, (int)a.rows, (int)a.cols,
                        1.0, a.data, (int)a.cols, b.data, 1, 0.0, out.data, 1);
        }
#else
        for (int64_t i = 0; i < a.rows; i++) {
            double acc = 0.0;
            const double *row = &a.data[i * a.cols];
            for (int64_t k = 0; k < a.cols; k++) acc += row[k] * b.data[k];
            out.data[i] = acc;
        }
#endif
        return out;
    }
    if (a.cols != b.rows) {
        fprintf(stderr, "NaluLang runtime error: matmul shape mismatch (%lldx%lld cannot multiply %lldx%lld).\\n",
                (long long)a.rows, (long long)a.cols, (long long)b.rows, (long long)b.cols);
        exit(1);
    }
    NaluTensor out = nalu_tensor_new(a.rows, b.cols);
#ifdef NALU_USE_ACCELERATE
    if (a.rows > 0 && b.cols > 0 && a.cols > 0) {
        cblas_dgemm(CblasRowMajor, CblasNoTrans, CblasNoTrans,
                    (int)a.rows, (int)b.cols, (int)a.cols,
                    1.0, a.data, (int)a.cols, b.data, (int)b.cols,
                    0.0, out.data, (int)b.cols);
    }
#else
    /* Cache-tiled 64x64 matmul with SIMD FMA when available. */
    const int64_t T = 64;
    for (int64_t ii = 0; ii < a.rows; ii += T) {
        int64_t imax = ii + T < a.rows ? ii + T : a.rows;
        for (int64_t kk = 0; kk < a.cols; kk += T) {
            int64_t kmax = kk + T < a.cols ? kk + T : a.cols;
            for (int64_t jj = 0; jj < b.cols; jj += T) {
                int64_t jmax = jj + T < b.cols ? jj + T : b.cols;
                for (int64_t i = ii; i < imax; i++) {
                    double *ci = &out.data[i * b.cols];
                    for (int64_t k = kk; k < kmax; k++) {
                        double aik = a.data[i * a.cols + k];
                        const double *bk = &b.data[k * b.cols];
                        int64_t j = jj;
#if defined(__AVX2__) && defined(__FMA__)
                        __m256d va = _mm256_set1_pd(aik);
                        for (; j + 4 <= jmax; j += 4) {
                            __m256d vc = _mm256_loadu_pd(ci + j);
                            __m256d vb = _mm256_loadu_pd(bk + j);
                            _mm256_storeu_pd(ci + j, _mm256_fmadd_pd(va, vb, vc));
                        }
#elif defined(__ARM_NEON)
                        float64x2_t va = vdupq_n_f64(aik);
                        for (; j + 2 <= jmax; j += 2) {
                            float64x2_t vc = vld1q_f64(ci + j);
                            float64x2_t vb = vld1q_f64(bk + j);
                            vst1q_f64(ci + j, vfmaq_f64(vc, va, vb));
                        }
#endif
                        for (; j < jmax; j++) ci[j] += aik * bk[j];
                    }
                }
            }
        }
    }
#endif
    return out;
}

NALU_FN NaluTensor nalu_matmul_relu(NaluTensor a, NaluTensor b) {
    NaluTensor out = nalu_matmul(a, b);
    for (int64_t i = 0; i < out.size; i++) {
        if (out.data[i] < 0.0) out.data[i] = 0.0;
    }
    return out;
}

NALU_FN NaluTensor nalu_matmul_sigmoid(NaluTensor a, NaluTensor b) {
    NaluTensor out = nalu_matmul(a, b);
    for (int64_t i = 0; i < out.size; i++) {
        out.data[i] = 1.0 / (1.0 + exp(-out.data[i]));
    }
    return out;
}

NALU_FN NaluTensor nalu_linear_relu(NaluTensor x, NaluTensor w, NaluTensor bias) {
    NaluTensor out = nalu_matmul(x, w);
    if (bias.size == out.cols) {
        for (int64_t r = 0; r < out.rows; r++) {
            double *row = &out.data[r * out.cols];
            for (int64_t c = 0; c < out.cols; c++) {
                double v = row[c] + bias.data[c];
                row[c] = v > 0.0 ? v : 0.0;
            }
        }
    } else if (bias.rows == out.rows && bias.cols == out.cols) {
        for (int64_t i = 0; i < out.size; i++) {
            double v = out.data[i] + bias.data[i];
            out.data[i] = v > 0.0 ? v : 0.0;
        }
    } else {
        fprintf(stderr, "NaluLang runtime error: linear_relu bias shape mismatch (output %lldx%lld, bias %lldx%lld).\\n",
                (long long)out.rows, (long long)out.cols, (long long)bias.rows, (long long)bias.cols);
        exit(1);
    }
    return out;
}

NALU_FN NaluTensor nalu_softmax(NaluTensor a) {
    NaluTensor out = nalu_tensor_new(a.rows, a.cols);
    for (int64_t r = 0; r < a.rows; r++) {
        const double *src = &a.data[r * a.cols];
        double *dst = &out.data[r * a.cols];
        double mx = src[0];
        for (int64_t c = 1; c < a.cols; c++) if (src[c] > mx) mx = src[c];
        double sum = 0.0;
        for (int64_t c = 0; c < a.cols; c++) {
            dst[c] = exp(src[c] - mx);
            sum += dst[c];
        }
        double inv = sum > 0.0 ? 1.0 / sum : 0.0;
        for (int64_t c = 0; c < a.cols; c++) dst[c] *= inv;
    }
    return out;
}

NALU_FN NaluTensor nalu_rmsnorm(NaluTensor a) {
    NaluTensor out = nalu_tensor_new(a.rows, a.cols);
    for (int64_t r = 0; r < a.rows; r++) {
        const double *src = &a.data[r * a.cols];
        double *dst = &out.data[r * a.cols];
        double ss = 0.0;
        for (int64_t c = 0; c < a.cols; c++) ss += src[c] * src[c];
        double inv = 1.0 / sqrt((a.cols > 0 ? ss / (double)a.cols : 0.0) + 1e-6);
        for (int64_t c = 0; c < a.cols; c++) dst[c] = src[c] * inv;
    }
    return out;
}

NALU_FN NaluTensor nalu_quantize(NaluTensor w, const char *mode) {
    if (!mode || (strcmp(mode, "ternary") != 0 && strcmp(mode, "q4") != 0)) {
        fprintf(stderr, "NaluLang runtime error: unknown quantize mode '%s' (expected 'ternary' or 'q4').\\n",
                mode ? mode : "");
        exit(1);
    }
    NaluTensor out = nalu_tensor_new(w.rows, w.cols);
    if (strcmp(mode, "q4") == 0) {
        out.qmode = 2;
        int64_t nblk = (w.size + 31) / 32;
        out.qdata = (uint8_t *)calloc((size_t)((w.size + 1) / 2 + 1), 1);
        out.qscales = (double *)calloc((size_t)(nblk > 0 ? nblk : 1), sizeof(double));
        if (!out.qdata || !out.qscales) exit(1);
        for (int64_t b = 0; b < nblk; b++) {
            int64_t start = b * 32;
            int64_t end = start + 32 < w.size ? start + 32 : w.size;
            double mx = 0.0;
            for (int64_t i = start; i < end; i++) {
                double av = fabs(w.data[i]);
                if (av > mx) mx = av;
            }
            double sc = mx > 1e-12 ? mx / 7.0 : 1.0;
            out.qscales[b] = sc;
            for (int64_t i = start; i < end; i++) {
                int q = (int)llround(w.data[i] / sc);
                if (q < -8) q = -8;
                if (q > 7) q = 7;
                uint8_t nib = (uint8_t)(q + 8);
                if (i & 1) out.qdata[i >> 1] |= (uint8_t)(nib << 4);
                else out.qdata[i >> 1] |= nib;
                out.data[i] = (double)q * sc;
            }
        }
        return out;
    }
    /* BitNet 1.58-bit ternary {-1, 0, +1}, packed 4 weights per byte (16x smaller than FP32). */
    out.qmode = 1;
    double abs_sum = 0.0;
    for (int64_t i = 0; i < w.size; i++) abs_sum += fabs(w.data[i]);
    double sc = (w.size > 0 && abs_sum > 1e-12) ? (abs_sum / (double)w.size) : 1.0;
    out.qscale = sc;
    out.qdata = (uint8_t *)calloc((size_t)((w.size + 3) / 4 + 1), 1);
    if (!out.qdata) exit(1);
    for (int64_t i = 0; i < w.size; i++) {
        double r = w.data[i] / sc;
        int q = r >= 0.5 ? 1 : (r <= -0.5 ? -1 : 0);
        uint8_t code = q == 1 ? 1u : (q == -1 ? 2u : 0u);
        out.qdata[i >> 2] |= (uint8_t)(code << ((i & 3) * 2));
        out.data[i] = (double)q * sc;
    }
    return out;
}

NALU_FN NaluTensor nalu_qmatmul(NaluTensor x, NaluTensor qw) {
    int64_t M = x.rows, K = x.cols, N = qw.cols;
    if (qw.qmode == 0) {
        if (M == 1 && K == qw.cols && K != qw.rows) {
            NaluTensor out = nalu_tensor_new(1, qw.rows);
            for (int64_t o = 0; o < qw.rows; o++) {
                double acc = 0.0;
                const double *row = &qw.data[o * K];
                for (int64_t k = 0; k < K; k++) acc += x.data[k] * row[k];
                out.data[o] = acc;
            }
            return out;
        }
        return nalu_matmul(x, qw);
    }
    if (M == 1 && K == qw.cols && K != qw.rows) {
        /* LLM linear layout: x (1 x K) @ qw (out x K)^T */
        int64_t O = qw.rows;
        NaluTensor out = nalu_tensor_new(1, O);
        for (int64_t o = 0; o < O; o++) {
            int64_t base = o * K;
            double acc = 0.0;
            if (qw.qmode == 1) {
                for (int64_t k = 0; k < K; k++) {
                    int64_t idx = base + k;
                    uint8_t code = (qw.qdata[idx >> 2] >> ((idx & 3) * 2)) & 3u;
                    if (code == 1u) acc += x.data[k];
                    else if (code == 2u) acc -= x.data[k];
                }
                out.data[o] = acc * qw.qscale;
            } else {
                for (int64_t k = 0; k < K; k++) {
                    int64_t idx = base + k;
                    uint8_t b = qw.qdata[idx >> 1];
                    int q = (int)((idx & 1) ? (b >> 4) : (b & 0x0Fu)) - 8;
                    acc += x.data[k] * ((double)q * qw.qscales[idx >> 5]);
                }
                out.data[o] = acc;
            }
        }
        return out;
    }
    if (x.cols != qw.rows) {
        fprintf(stderr, "NaluLang runtime error: qmatmul shape mismatch (%lldx%lld cannot multiply %lldx%lld).\\n",
                (long long)x.rows, (long long)x.cols, (long long)qw.rows, (long long)qw.cols);
        exit(1);
    }
    NaluTensor out = nalu_tensor_new(M, N);
    if (qw.qmode == 1) {
        /* Zero-multiply BitNet 1.58-bit matmul: inner loop uses only add/sub. */
        for (int64_t i = 0; i < M; i++) {
            double *ci = &out.data[i * N];
            for (int64_t k = 0; k < K; k++) {
                double xv = x.data[i * K + k];
                int64_t row_off = k * N;
                for (int64_t j = 0; j < N; j++) {
                    int64_t idx = row_off + j;
                    uint8_t code = (qw.qdata[idx >> 2] >> ((idx & 3) * 2)) & 3u;
                    if (code == 1u) ci[j] += xv;
                    else if (code == 2u) ci[j] -= xv;
                }
            }
            for (int64_t j = 0; j < N; j++) ci[j] *= qw.qscale;
        }
    } else {
        for (int64_t i = 0; i < M; i++) {
            double *ci = &out.data[i * N];
            for (int64_t k = 0; k < K; k++) {
                double xv = x.data[i * K + k];
                int64_t row_off = k * N;
                for (int64_t j = 0; j < N; j++) {
                    int64_t idx = row_off + j;
                    uint8_t b = qw.qdata[idx >> 1];
                    int q = (int)((idx & 1) ? (b >> 4) : (b & 0x0Fu)) - 8;
                    ci[j] += xv * ((double)q * qw.qscales[idx >> 5]);
                }
            }
        }
    }
    return out;
}

NALU_FN NaluTensor nalu_relu_t(NaluTensor a) {
    NaluTensor out = nalu_tensor_new(a.rows, a.cols);
    for (int64_t i = 0; i < a.size; i++) out.data[i] = a.data[i] > 0.0 ? a.data[i] : 0.0;
    return out;
}

NALU_FN NaluTensor nalu_sigmoid_t(NaluTensor a) {
    NaluTensor out = nalu_tensor_new(a.rows, a.cols);
    for (int64_t i = 0; i < a.size; i++) out.data[i] = 1.0 / (1.0 + exp(-a.data[i]));
    return out;
}

NALU_FN double nalu_mse_t(NaluTensor a, NaluTensor b) {
    if (a.size != b.size) {
        fprintf(stderr, "NaluLang runtime error: mse tensor length mismatch (%lld vs %lld).\\n",
                (long long)a.size, (long long)b.size);
        exit(1);
    }
    int64_t n = a.size;
    if (n == 0) return 0.0;
    double acc = 0.0;
    for (int64_t i = 0; i < n; i++) {
        double d = a.data[i] - b.data[i];
        acc += d * d;
    }
    return acc / (double)n;
}

NALU_FN double nalu_sum(NaluTensor a) {
    double acc = 0.0;
    for (int64_t i = 0; i < a.size; i++) acc += a.data[i];
    return acc;
}

NALU_FN double nalu_mean(NaluTensor a) {
    return a.size > 0 ? nalu_sum(a) / (double)a.size : 0.0;
}

NALU_FN NaluTensor nalu_t_add(NaluTensor a, NaluTensor b) {
    if (a.rows != b.rows || a.cols != b.cols) {
        fprintf(stderr, "NaluLang runtime error: tensor shape mismatch (%lldx%lld vs %lldx%lld).\\n",
                (long long)a.rows, (long long)a.cols, (long long)b.rows, (long long)b.cols);
        exit(1);
    }
    NaluTensor out = nalu_tensor_new(a.rows, a.cols);
    for (int64_t i = 0; i < out.size; i++) out.data[i] = a.data[i] + b.data[i];
    return out;
}

NALU_FN NaluTensor nalu_t_sub(NaluTensor a, NaluTensor b) {
    if (a.rows != b.rows || a.cols != b.cols) {
        fprintf(stderr, "NaluLang runtime error: tensor shape mismatch (%lldx%lld vs %lldx%lld).\\n",
                (long long)a.rows, (long long)a.cols, (long long)b.rows, (long long)b.cols);
        exit(1);
    }
    NaluTensor out = nalu_tensor_new(a.rows, a.cols);
    for (int64_t i = 0; i < out.size; i++) out.data[i] = a.data[i] - b.data[i];
    return out;
}

NALU_FN NaluTensor nalu_t_mul(NaluTensor a, NaluTensor b) {
    if (a.rows != b.rows || a.cols != b.cols) {
        fprintf(stderr, "NaluLang runtime error: tensor shape mismatch (%lldx%lld vs %lldx%lld).\\n",
                (long long)a.rows, (long long)a.cols, (long long)b.rows, (long long)b.cols);
        exit(1);
    }
    NaluTensor out = nalu_tensor_new(a.rows, a.cols);
    for (int64_t i = 0; i < out.size; i++) out.data[i] = a.data[i] * b.data[i];
    return out;
}

NALU_FN NaluTensor nalu_t_scale(NaluTensor a, double s) {
    NaluTensor out = nalu_tensor_new(a.rows, a.cols);
    for (int64_t i = 0; i < out.size; i++) out.data[i] = a.data[i] * s;
    return out;
}

NALU_FN NaluTensor nalu_t_shift(NaluTensor a, double s) {
    NaluTensor out = nalu_tensor_new(a.rows, a.cols);
    for (int64_t i = 0; i < out.size; i++) out.data[i] = a.data[i] + s;
    return out;
}

NALU_FN NaluTensor nalu_t_rsub(double s, NaluTensor a) {
    NaluTensor out = nalu_tensor_new(a.rows, a.cols);
    for (int64_t i = 0; i < out.size; i++) out.data[i] = s - a.data[i];
    return out;
}

NALU_FN void nalu_print_tensor(NaluTensor t) {
    if (t.rows <= 1) {
        printf("[");
        for (int64_t i = 0; i < t.size; i++) {
            if (i > 0) printf(", ");
            nalu_print_f64(t.data[i]);
        }
        printf("]");
        return;
    }
    printf("[");
    for (int64_t r = 0; r < t.rows; r++) {
        if (r > 0) printf(", ");
        printf("[");
        for (int64_t c = 0; c < t.cols; c++) {
            if (c > 0) printf(", ");
            nalu_print_f64(t.data[r * t.cols + c]);
        }
        printf("]");
    }
    printf("]");
}
""".strip()

_CPP_TENSOR_RUNTIME = """
#ifdef NALU_USE_ACCELERATE
#include <Accelerate/Accelerate.h>
#endif

struct NaluTensor {
    int64_t rows;
    int64_t cols;
    int64_t size;
    std::vector<double> data;
    int qmode = 0;
    double qscale = 1.0;
    std::vector<uint8_t> qdata;
    std::vector<double> qscales;

    NaluTensor(int64_t r = 0, int64_t c = 0, double fill = 0.0)
        : rows(r), cols(c), size(0) {
        if (r < 0 || c < 0) {
            std::fprintf(stderr, "NaluLang runtime error: tensor dimensions cannot be negative (%lldx%lld).\\n",
                         static_cast<long long>(r), static_cast<long long>(c));
            std::exit(1);
        }
        size = r * c;
        data.assign(static_cast<size_t>(size), fill);
    }
    NaluTensor(int64_t r, int64_t c, std::initializer_list<double> vals)
        : rows(r), cols(c), size(r * c), data(vals) {}
};

NALU_FN double nalu_t_get1(const NaluTensor &t, int64_t idx) {
    if (idx < 0 || idx >= t.size) {
        std::fprintf(stderr, "NaluLang runtime error: tensor index %lld out of bounds (len %lld).\\n",
                     static_cast<long long>(idx), static_cast<long long>(t.size));
        std::exit(1);
    }
    return t.data[static_cast<size_t>(idx)];
}

NALU_FN double nalu_t_get2(const NaluTensor &t, int64_t r, int64_t c) {
    if (r < 0 || r >= t.rows || c < 0 || c >= t.cols) {
        std::fprintf(stderr, "NaluLang runtime error: tensor index [%lld, %lld] out of bounds (%lldx%lld).\\n",
                     static_cast<long long>(r), static_cast<long long>(c),
                     static_cast<long long>(t.rows), static_cast<long long>(t.cols));
        std::exit(1);
    }
    return t.data[static_cast<size_t>(r * t.cols + c)];
}

NALU_FN double *nalu_t_ptr1(NaluTensor *t, int64_t idx) {
    if (idx < 0 || idx >= t->size) {
        std::fprintf(stderr, "NaluLang runtime error: tensor index %lld out of bounds (len %lld).\\n",
                     static_cast<long long>(idx), static_cast<long long>(t->size));
        std::exit(1);
    }
    return &t->data[static_cast<size_t>(idx)];
}

NALU_FN double *nalu_t_ptr2(NaluTensor *t, int64_t r, int64_t c) {
    if (r < 0 || r >= t->rows || c < 0 || c >= t->cols) {
        std::fprintf(stderr, "NaluLang runtime error: tensor index [%lld, %lld] out of bounds (%lldx%lld).\\n",
                     static_cast<long long>(r), static_cast<long long>(c),
                     static_cast<long long>(t->rows), static_cast<long long>(t->cols));
        std::exit(1);
    }
    return &t->data[static_cast<size_t>(r * t->cols + c)];
}

NALU_FN NaluTensor nalu_zeros(int64_t rows, int64_t cols) { return NaluTensor(rows, cols, 0.0); }
NALU_FN NaluTensor nalu_ones(int64_t rows, int64_t cols) { return NaluTensor(rows, cols, 1.0); }

NALU_FN double nalu_dot(const NaluTensor &a, const NaluTensor &b) {
    if (a.size != b.size) {
        std::fprintf(stderr, "NaluLang runtime error: dot tensor length mismatch (%lld vs %lld).\\n",
                     static_cast<long long>(a.size), static_cast<long long>(b.size));
        std::exit(1);
    }
    int64_t n = a.size;
#ifdef NALU_USE_ACCELERATE
    double acc = 0.0;
    if (n > 0) vDSP_dotprD(a.data.data(), 1, b.data.data(), 1, &acc, static_cast<vDSP_Length>(n));
    return acc;
#else
    double acc = 0.0;
    for (int64_t i = 0; i < n; i++) acc += a.data[i] * b.data[i];
    return acc;
#endif
}

NALU_FN NaluTensor nalu_matmul(const NaluTensor &a, const NaluTensor &b) {
    if (b.rows == 1 && b.cols == a.cols) {
        NaluTensor out(1, a.rows, 0.0);
#ifdef NALU_USE_ACCELERATE
        if (a.rows > 0 && a.cols > 0) {
            cblas_dgemv(CblasRowMajor, CblasNoTrans, static_cast<int>(a.rows), static_cast<int>(a.cols),
                        1.0, a.data.data(), static_cast<int>(a.cols), b.data.data(), 1, 0.0, out.data.data(), 1);
        }
#else
        for (int64_t i = 0; i < a.rows; i++) {
            double acc = 0.0;
            const double *row = &a.data[i * a.cols];
            for (int64_t k = 0; k < a.cols; k++) acc += row[k] * b.data[k];
            out.data[i] = acc;
        }
#endif
        return out;
    }
    if (a.cols != b.rows) {
        std::fprintf(stderr, "NaluLang runtime error: matmul shape mismatch (%lldx%lld cannot multiply %lldx%lld).\\n",
                     static_cast<long long>(a.rows), static_cast<long long>(a.cols),
                     static_cast<long long>(b.rows), static_cast<long long>(b.cols));
        std::exit(1);
    }
    NaluTensor out(a.rows, b.cols, 0.0);
#ifdef NALU_USE_ACCELERATE
    if (a.rows > 0 && b.cols > 0 && a.cols > 0) {
        cblas_dgemm(CblasRowMajor, CblasNoTrans, CblasNoTrans,
                    static_cast<int>(a.rows), static_cast<int>(b.cols), static_cast<int>(a.cols),
                    1.0, a.data.data(), static_cast<int>(a.cols), b.data.data(), static_cast<int>(b.cols),
                    0.0, out.data.data(), static_cast<int>(b.cols));
    }
#else
    for (int64_t i = 0; i < a.rows; i++) {
        for (int64_t k = 0; k < a.cols; k++) {
            double aik = a.data[i * a.cols + k];
            const double *bk = &b.data[k * b.cols];
            double *ci = &out.data[i * b.cols];
            for (int64_t j = 0; j < b.cols; j++) ci[j] += aik * bk[j];
        }
    }
#endif
    return out;
}

NALU_FN NaluTensor nalu_matmul_relu(const NaluTensor &a, const NaluTensor &b) {
    NaluTensor out = nalu_matmul(a, b);
    for (double &v : out.data) if (v < 0.0) v = 0.0;
    return out;
}

NALU_FN NaluTensor nalu_matmul_sigmoid(const NaluTensor &a, const NaluTensor &b) {
    NaluTensor out = nalu_matmul(a, b);
    for (double &v : out.data) v = 1.0 / (1.0 + std::exp(-v));
    return out;
}

NALU_FN NaluTensor nalu_linear_relu(const NaluTensor &x, const NaluTensor &w, const NaluTensor &bias) {
    NaluTensor out = nalu_matmul(x, w);
    if (bias.size == out.cols) {
        for (int64_t r = 0; r < out.rows; r++) {
            double *row = &out.data[r * out.cols];
            for (int64_t c = 0; c < out.cols; c++) {
                double v = row[c] + bias.data[c];
                row[c] = v > 0.0 ? v : 0.0;
            }
        }
    } else if (bias.rows == out.rows && bias.cols == out.cols) {
        for (int64_t i = 0; i < out.size; i++) {
            double v = out.data[i] + bias.data[i];
            out.data[i] = v > 0.0 ? v : 0.0;
        }
    } else {
        std::fprintf(stderr, "NaluLang runtime error: linear_relu bias shape mismatch (output %lldx%lld, bias %lldx%lld).\\n",
                     static_cast<long long>(out.rows), static_cast<long long>(out.cols),
                     static_cast<long long>(bias.rows), static_cast<long long>(bias.cols));
        std::exit(1);
    }
    return out;
}

NALU_FN NaluTensor nalu_softmax(const NaluTensor &a) {
    NaluTensor out(a.rows, a.cols, 0.0);
    for (int64_t r = 0; r < a.rows; r++) {
        const double *src = &a.data[r * a.cols];
        double *dst = &out.data[r * a.cols];
        double mx = src[0];
        for (int64_t c = 1; c < a.cols; c++) if (src[c] > mx) mx = src[c];
        double sum = 0.0;
        for (int64_t c = 0; c < a.cols; c++) { dst[c] = std::exp(src[c] - mx); sum += dst[c]; }
        double inv = sum > 0.0 ? 1.0 / sum : 0.0;
        for (int64_t c = 0; c < a.cols; c++) dst[c] *= inv;
    }
    return out;
}

NALU_FN NaluTensor nalu_rmsnorm(const NaluTensor &a) {
    NaluTensor out(a.rows, a.cols, 0.0);
    for (int64_t r = 0; r < a.rows; r++) {
        const double *src = &a.data[r * a.cols];
        double *dst = &out.data[r * a.cols];
        double ss = 0.0;
        for (int64_t c = 0; c < a.cols; c++) ss += src[c] * src[c];
        double inv = 1.0 / std::sqrt((a.cols > 0 ? ss / static_cast<double>(a.cols) : 0.0) + 1e-6);
        for (int64_t c = 0; c < a.cols; c++) dst[c] = src[c] * inv;
    }
    return out;
}

NALU_FN NaluTensor nalu_quantize(const NaluTensor &w, const std::string &mode) {
    if (mode != "ternary" && mode != "q4") {
        std::fprintf(stderr, "NaluLang runtime error: unknown quantize mode '%s' (expected 'ternary' or 'q4').\\n",
                     mode.c_str());
        std::exit(1);
    }
    NaluTensor out(w.rows, w.cols, 0.0);
    if (mode == "q4") {
        out.qmode = 2;
        int64_t nblk = (w.size + 31) / 32;
        out.qdata.assign(static_cast<size_t>((w.size + 1) / 2 + 1), 0);
        out.qscales.assign(static_cast<size_t>(nblk > 0 ? nblk : 1), 1.0);
        for (int64_t b = 0; b < nblk; b++) {
            int64_t start = b * 32;
            int64_t end = start + 32 < w.size ? start + 32 : w.size;
            double mx = 0.0;
            for (int64_t i = start; i < end; i++) mx = std::max(mx, std::fabs(w.data[i]));
            double sc = mx > 1e-12 ? mx / 7.0 : 1.0;
            out.qscales[b] = sc;
            for (int64_t i = start; i < end; i++) {
                int q = static_cast<int>(std::llround(w.data[i] / sc));
                if (q < -8) q = -8;
                if (q > 7) q = 7;
                uint8_t nib = static_cast<uint8_t>(q + 8);
                if (i & 1) out.qdata[i >> 1] |= static_cast<uint8_t>(nib << 4);
                else out.qdata[i >> 1] |= nib;
                out.data[i] = static_cast<double>(q) * sc;
            }
        }
        return out;
    }
    out.qmode = 1;
    double abs_sum = 0.0;
    for (int64_t i = 0; i < w.size; i++) abs_sum += std::fabs(w.data[i]);
    double sc = (w.size > 0 && abs_sum > 1e-12) ? (abs_sum / static_cast<double>(w.size)) : 1.0;
    out.qscale = sc;
    out.qdata.assign(static_cast<size_t>((w.size + 3) / 4 + 1), 0);
    for (int64_t i = 0; i < w.size; i++) {
        double r = w.data[i] / sc;
        int q = r >= 0.5 ? 1 : (r <= -0.5 ? -1 : 0);
        uint8_t code = q == 1 ? 1u : (q == -1 ? 2u : 0u);
        out.qdata[i >> 2] |= static_cast<uint8_t>(code << ((i & 3) * 2));
        out.data[i] = static_cast<double>(q) * sc;
    }
    return out;
}

NALU_FN NaluTensor nalu_qmatmul(const NaluTensor &x, const NaluTensor &qw) {
    int64_t M = x.rows, K = x.cols, N = qw.cols;
    if (qw.qmode == 0) {
        if (M == 1 && K == qw.cols && K != qw.rows) {
            NaluTensor out(1, qw.rows, 0.0);
            for (int64_t o = 0; o < qw.rows; o++) {
                double acc = 0.0;
                const double *row = &qw.data[static_cast<size_t>(o * K)];
                for (int64_t k = 0; k < K; k++) acc += x.data[static_cast<size_t>(k)] * row[k];
                out.data[static_cast<size_t>(o)] = acc;
            }
            return out;
        }
        return nalu_matmul(x, qw);
    }
    if (M == 1 && K == qw.cols && K != qw.rows) {
        int64_t O = qw.rows;
        NaluTensor out(1, O, 0.0);
        for (int64_t o = 0; o < O; o++) {
            int64_t base = o * K;
            double acc = 0.0;
            if (qw.qmode == 1) {
                for (int64_t k = 0; k < K; k++) {
                    int64_t idx = base + k;
                    uint8_t code = (qw.qdata[idx >> 2] >> ((idx & 3) * 2)) & 3u;
                    if (code == 1u) acc += x.data[k];
                    else if (code == 2u) acc -= x.data[k];
                }
                out.data[o] = acc * qw.qscale;
            } else {
                for (int64_t k = 0; k < K; k++) {
                    int64_t idx = base + k;
                    uint8_t b = qw.qdata[idx >> 1];
                    int q = static_cast<int>((idx & 1) ? (b >> 4) : (b & 0x0Fu)) - 8;
                    acc += x.data[k] * (static_cast<double>(q) * qw.qscales[idx >> 5]);
                }
                out.data[o] = acc;
            }
        }
        return out;
    }
    if (x.cols != qw.rows) {
        std::fprintf(stderr, "NaluLang runtime error: qmatmul shape mismatch (%lldx%lld cannot multiply %lldx%lld).\\n",
                     static_cast<long long>(x.rows), static_cast<long long>(x.cols),
                     static_cast<long long>(qw.rows), static_cast<long long>(qw.cols));
        std::exit(1);
    }
    NaluTensor out(M, N, 0.0);
    if (qw.qmode == 1) {
        for (int64_t i = 0; i < M; i++) {
            double *ci = &out.data[i * N];
            for (int64_t k = 0; k < K; k++) {
                double xv = x.data[i * K + k];
                int64_t row_off = k * N;
                for (int64_t j = 0; j < N; j++) {
                    int64_t idx = row_off + j;
                    uint8_t code = (qw.qdata[idx >> 2] >> ((idx & 3) * 2)) & 3u;
                    if (code == 1u) ci[j] += xv;
                    else if (code == 2u) ci[j] -= xv;
                }
            }
            for (int64_t j = 0; j < N; j++) ci[j] *= qw.qscale;
        }
    } else {
        for (int64_t i = 0; i < M; i++) {
            double *ci = &out.data[i * N];
            for (int64_t k = 0; k < K; k++) {
                double xv = x.data[i * K + k];
                int64_t row_off = k * N;
                for (int64_t j = 0; j < N; j++) {
                    int64_t idx = row_off + j;
                    uint8_t b = qw.qdata[idx >> 1];
                    int q = static_cast<int>((idx & 1) ? (b >> 4) : (b & 0x0Fu)) - 8;
                    ci[j] += xv * (static_cast<double>(q) * qw.qscales[idx >> 5]);
                }
            }
        }
    }
    return out;
}

NALU_FN NaluTensor nalu_relu_t(const NaluTensor &a) {
    NaluTensor out(a.rows, a.cols, 0.0);
    for (int64_t i = 0; i < a.size; i++) out.data[i] = a.data[i] > 0.0 ? a.data[i] : 0.0;
    return out;
}

NALU_FN NaluTensor nalu_sigmoid_t(const NaluTensor &a) {
    NaluTensor out(a.rows, a.cols, 0.0);
    for (int64_t i = 0; i < a.size; i++) out.data[i] = 1.0 / (1.0 + std::exp(-a.data[i]));
    return out;
}

NALU_FN double nalu_mse_t(const NaluTensor &a, const NaluTensor &b) {
    if (a.size != b.size) {
        std::fprintf(stderr, "NaluLang runtime error: mse tensor length mismatch (%lld vs %lld).\\n",
                     static_cast<long long>(a.size), static_cast<long long>(b.size));
        std::exit(1);
    }
    int64_t n = a.size;
    if (n == 0) return 0.0;
    double acc = 0.0;
    for (int64_t i = 0; i < n; i++) {
        double d = a.data[i] - b.data[i];
        acc += d * d;
    }
    return acc / static_cast<double>(n);
}

NALU_FN double nalu_sum(const NaluTensor &a) {
    double acc = 0.0;
    for (int64_t i = 0; i < a.size; i++) acc += a.data[i];
    return acc;
}

NALU_FN double nalu_mean(const NaluTensor &a) {
    return a.size > 0 ? nalu_sum(a) / static_cast<double>(a.size) : 0.0;
}

NALU_FN NaluTensor nalu_t_add(const NaluTensor &a, const NaluTensor &b) {
    if (a.rows != b.rows || a.cols != b.cols) {
        std::fprintf(stderr, "NaluLang runtime error: tensor shape mismatch (%lldx%lld vs %lldx%lld).\\n",
                     static_cast<long long>(a.rows), static_cast<long long>(a.cols),
                     static_cast<long long>(b.rows), static_cast<long long>(b.cols));
        std::exit(1);
    }
    NaluTensor out(a.rows, a.cols, 0.0);
    for (int64_t i = 0; i < out.size; i++) out.data[i] = a.data[i] + b.data[i];
    return out;
}

NALU_FN NaluTensor nalu_t_sub(const NaluTensor &a, const NaluTensor &b) {
    if (a.rows != b.rows || a.cols != b.cols) {
        std::fprintf(stderr, "NaluLang runtime error: tensor shape mismatch (%lldx%lld vs %lldx%lld).\\n",
                     static_cast<long long>(a.rows), static_cast<long long>(a.cols),
                     static_cast<long long>(b.rows), static_cast<long long>(b.cols));
        std::exit(1);
    }
    NaluTensor out(a.rows, a.cols, 0.0);
    for (int64_t i = 0; i < out.size; i++) out.data[i] = a.data[i] - b.data[i];
    return out;
}

NALU_FN NaluTensor nalu_t_mul(const NaluTensor &a, const NaluTensor &b) {
    if (a.rows != b.rows || a.cols != b.cols) {
        std::fprintf(stderr, "NaluLang runtime error: tensor shape mismatch (%lldx%lld vs %lldx%lld).\\n",
                     static_cast<long long>(a.rows), static_cast<long long>(a.cols),
                     static_cast<long long>(b.rows), static_cast<long long>(b.cols));
        std::exit(1);
    }
    NaluTensor out(a.rows, a.cols, 0.0);
    for (int64_t i = 0; i < out.size; i++) out.data[i] = a.data[i] * b.data[i];
    return out;
}

NALU_FN NaluTensor nalu_t_scale(const NaluTensor &a, double s) {
    NaluTensor out(a.rows, a.cols, 0.0);
    for (int64_t i = 0; i < out.size; i++) out.data[i] = a.data[i] * s;
    return out;
}

NALU_FN NaluTensor nalu_t_shift(const NaluTensor &a, double s) {
    NaluTensor out(a.rows, a.cols, 0.0);
    for (int64_t i = 0; i < out.size; i++) out.data[i] = a.data[i] + s;
    return out;
}

NALU_FN NaluTensor nalu_t_rsub(double s, const NaluTensor &a) {
    NaluTensor out(a.rows, a.cols, 0.0);
    for (int64_t i = 0; i < out.size; i++) out.data[i] = s - a.data[i];
    return out;
}

NALU_FN void nalu_print_tensor(const NaluTensor &t) {
    if (t.rows <= 1) {
        std::printf("[");
        for (int64_t i = 0; i < t.size; i++) {
            if (i > 0) std::printf(", ");
            nalu_print_f64(t.data[i]);
        }
        std::printf("]");
        return;
    }
    std::printf("[");
    for (int64_t r = 0; r < t.rows; r++) {
        if (r > 0) std::printf(", ");
        std::printf("[");
        for (int64_t c = 0; c < t.cols; c++) {
            if (c > 0) std::printf(", ");
            nalu_print_f64(t.data[r * t.cols + c]);
        }
        std::printf("]");
    }
    std::printf("]");
}
""".strip()

# Native local file store (zero external link dependencies, cross-platform).
_C_STORE_RUNTIME = """
#ifdef _WIN32
#include <direct.h>
#define NALU_MKDIR(p) _mkdir(p)
#else
#include <sys/stat.h>
#define NALU_MKDIR(p) mkdir(p, 0700)
#endif

NALU_FN void nalu_store_path(const char *name, char *buf, size_t cap) {
    const char *dir = getenv("NALU_STORE_DIR");
    if (!dir || !dir[0]) dir = ".nalu_store";
    NALU_MKDIR(dir);
    char safe[128];
    size_t j = 0;
    for (size_t i = 0; name && name[i] && j + 1 < sizeof(safe); i++) {
        unsigned char c = (unsigned char)name[i];
        safe[j++] = (isalnum(c) || c == '_' || c == '-') ? (char)c : '_';
    }
    if (j == 0) { safe[0] = 'd'; safe[1] = 'b'; j = 2; }
    safe[j] = '\\0';
    snprintf(buf, cap, "%s/%s.naludb", dir, safe);
}

NALU_FN void nalu_store_escape(FILE *fp, const char *s) {
    for (const char *p = s; p && *p; p++) {
        if (*p == '\\\\') fputs("\\\\\\\\", fp);
        else if (*p == '\\t') fputs("\\\\t", fp);
        else if (*p == '\\n') fputs("\\\\n", fp);
        else if (*p == '\\r') fputs("\\\\r", fp);
        else fputc(*p, fp);
    }
}

NALU_FN void nalu_store_unescape(const char *src, size_t len, char *dst, size_t cap) {
    size_t j = 0;
    for (size_t i = 0; i < len && j + 1 < cap; i++) {
        if (src[i] == '\\\\' && i + 1 < len) {
            i++;
            if (src[i] == 't') dst[j++] = '\\t';
            else if (src[i] == 'n') dst[j++] = '\\n';
            else if (src[i] == 'r') dst[j++] = '\\r';
            else dst[j++] = src[i];
        } else {
            dst[j++] = src[i];
        }
    }
    dst[j] = '\\0';
}

NALU_FN void nalu_lower_copy(const char *src, char *dst, size_t cap) {
    size_t i = 0;
    for (; src && src[i] && i + 1 < cap; i++) dst[i] = (char)tolower((unsigned char)src[i]);
    dst[i] = '\\0';
}

NALU_FN void nalu_store_save(const char *name, const char *key, const char *val) {
    char path[512];
    nalu_store_path(name, path, sizeof(path));
    char tmp[540];
    snprintf(tmp, sizeof(tmp), "%s.tmp", path);
    FILE *in = fopen(path, "r");
    FILE *out = fopen(tmp, "w");
    if (!out) { if (in) fclose(in); return; }
    if (in) {
        char line[8192];
        char kbuf[2048];
        while (fgets(line, sizeof(line), in)) {
            char *tab = strchr(line, '\\t');
            if (!tab) continue;
            nalu_store_unescape(line, (size_t)(tab - line), kbuf, sizeof(kbuf));
            if (strcmp(kbuf, key) != 0) fputs(line, out);
        }
        fclose(in);
    }
    nalu_store_escape(out, key);
    fputc('\\t', out);
    nalu_store_escape(out, val);
    fputc('\\n', out);
    fclose(out);
    remove(path);
    rename(tmp, path);
}

NALU_FN int nalu_score_entry(const char *ql, const char *kl, const char *vl) {
    int score = 0;
    if (strcmp(kl, ql) == 0) score += 1000;
    if (ql[0] && (strstr(kl, ql) || strstr(vl, ql))) score += 100;
    char tok[128];
    size_t i = 0;
    while (ql[i]) {
        while (ql[i] && !isalnum((unsigned char)ql[i])) i++;
        size_t j = 0;
        while (ql[i] && isalnum((unsigned char)ql[i]) && j + 1 < sizeof(tok)) tok[j++] = ql[i++];
        tok[j] = '\\0';
        if (j >= 2) {
            if (strstr(kl, tok)) score += 15;
            else if (strstr(vl, tok)) score += 10;
        }
    }
    return score;
}

NALU_FN char *nalu_store_find(const char *name, const char *query) {
    char path[512];
    nalu_store_path(name, path, sizeof(path));
    FILE *in = fopen(path, "r");
    if (!in) return nalu_str_dup("");
    char ql[1024];
    nalu_lower_copy(query, ql, sizeof(ql));
    char line[8192], kbuf[2048], vbuf[4096], kl[2048], vl[4096], best[4096];
    best[0] = '\\0';
    int best_score = 0;
    while (fgets(line, sizeof(line), in)) {
        size_t ll = strlen(line);
        while (ll > 0 && (line[ll - 1] == '\\n' || line[ll - 1] == '\\r')) line[--ll] = '\\0';
        char *tab = strchr(line, '\\t');
        if (!tab) continue;
        nalu_store_unescape(line, (size_t)(tab - line), kbuf, sizeof(kbuf));
        nalu_store_unescape(tab + 1, strlen(tab + 1), vbuf, sizeof(vbuf));
        nalu_lower_copy(kbuf, kl, sizeof(kl));
        nalu_lower_copy(vbuf, vl, sizeof(vl));
        int sc = nalu_score_entry(ql, kl, vl);
        if (sc > best_score) {
            best_score = sc;
            strncpy(best, vbuf, sizeof(best) - 1);
            best[sizeof(best) - 1] = '\\0';
        }
    }
    fclose(in);
    return nalu_str_dup(best);
}
""".strip()

_C_STR_DUP_HELPER = """
NALU_FN char *nalu_str_dup(const char *s) {
    size_t n = s ? strlen(s) : 0;
    char *out = (char *)malloc(n + 1);
    if (!out) exit(1);
    if (n) memcpy(out, s, n);
    out[n] = '\\0';
    return out;
}
""".strip()

_CPP_STORE_RUNTIME = """
#ifdef _WIN32
#include <direct.h>
#define NALU_MKDIR(p) _mkdir(p)
#else
#include <sys/stat.h>
#define NALU_MKDIR(p) mkdir(p, 0700)
#endif

NALU_FN std::string nalu_store_path(const std::string &name) {
    const char *env = std::getenv("NALU_STORE_DIR");
    std::string dir = (env && env[0]) ? env : ".nalu_store";
    NALU_MKDIR(dir.c_str());
    std::string safe;
    for (unsigned char c : name) {
        safe.push_back((std::isalnum(c) || c == '_' || c == '-') ? static_cast<char>(c) : '_');
    }
    if (safe.empty()) safe = "db";
    return dir + "/" + safe + ".naludb";
}

NALU_FN std::string nalu_store_escape(const std::string &s) {
    std::string out;
    for (char c : s) {
        if (c == '\\\\') out += "\\\\\\\\";
        else if (c == '\\t') out += "\\\\t";
        else if (c == '\\n') out += "\\\\n";
        else if (c == '\\r') out += "\\\\r";
        else out.push_back(c);
    }
    return out;
}

NALU_FN std::string nalu_store_unescape(const std::string &s) {
    std::string out;
    for (size_t i = 0; i < s.size(); i++) {
        if (s[i] == '\\\\' && i + 1 < s.size()) {
            i++;
            if (s[i] == 't') out.push_back('\\t');
            else if (s[i] == 'n') out.push_back('\\n');
            else if (s[i] == 'r') out.push_back('\\r');
            else out.push_back(s[i]);
        } else {
            out.push_back(s[i]);
        }
    }
    return out;
}

NALU_FN std::string nalu_lower(const std::string &s) {
    std::string out = s;
    for (char &c : out) c = static_cast<char>(std::tolower(static_cast<unsigned char>(c)));
    return out;
}

NALU_FN void nalu_store_save(const std::string &name, const std::string &key, const std::string &val) {
    std::string path = nalu_store_path(name);
    std::string tmp = path + ".tmp";
    std::ifstream in(path);
    std::ofstream out(tmp);
    std::string line;
    while (std::getline(in, line)) {
        auto tab = line.find('\\t');
        if (tab == std::string::npos) continue;
        if (nalu_store_unescape(line.substr(0, tab)) != key) out << line << "\\n";
    }
    out << nalu_store_escape(key) << "\\t" << nalu_store_escape(val) << "\\n";
    out.close();
    in.close();
    std::remove(path.c_str());
    std::rename(tmp.c_str(), path.c_str());
}

NALU_FN std::string nalu_store_find(const std::string &name, const std::string &query) {
    std::ifstream in(nalu_store_path(name));
    if (!in) return "";
    std::string ql = nalu_lower(query);
    std::string line, best;
    int best_score = 0;
    while (std::getline(in, line)) {
        auto tab = line.find('\\t');
        if (tab == std::string::npos) continue;
        std::string k = nalu_store_unescape(line.substr(0, tab));
        std::string v = nalu_store_unescape(line.substr(tab + 1));
        std::string kl = nalu_lower(k);
        std::string vl = nalu_lower(v);
        int sc = 0;
        if (kl == ql) sc += 1000;
        if (!ql.empty() && (kl.find(ql) != std::string::npos || vl.find(ql) != std::string::npos)) sc += 100;
        size_t i = 0;
        while (i < ql.size()) {
            while (i < ql.size() && !std::isalnum(static_cast<unsigned char>(ql[i]))) i++;
            size_t start = i;
            while (i < ql.size() && std::isalnum(static_cast<unsigned char>(ql[i]))) i++;
            if (i - start >= 2) {
                std::string tok = ql.substr(start, i - start);
                if (kl.find(tok) != std::string::npos) sc += 15;
                else if (vl.find(tok) != std::string::npos) sc += 10;
            }
        }
        if (sc > best_score) {
            best_score = sc;
            best = v;
        }
    }
    return best;
}
""".strip()


class _CEmitter:
    def __init__(self, checked: CheckResult, *, cpp: bool) -> None:
        self.checked = checked
        self.cpp = cpp
        self.lines: list[str] = []
        self.indent = 0
        self.tmp_id = 0
        self.returned_vars: set[str] = set()
        self.current_fn_decl: FnDecl | None = None

    def _ctype(self, t: str, *, as_param: bool = False) -> str:
        if t == INT:
            return "int64_t"
        if t == FLOAT:
            return "double"
        if t == BOOL:
            return "bool"
        if t == STR:
            if self.cpp:
                return "const std::string &" if as_param else "std::string"
            return "const char *"
        if t == TENSOR:
            return "const NaluTensor &" if (self.cpp and as_param) else "NaluTensor"
        if t in self.checked.structs:
            return f"const {_ident(t)} &" if (self.cpp and as_param) else _ident(t)
        if t in self.checked.enums:
            return _ident(t)
        return "void"

    def emit(self, text: str = "") -> None:
        pad = "    " * self.indent if text else ""
        self.lines.append(f"{pad}{text}")

    def fresh(self, prefix: str) -> str:
        self.tmp_id += 1
        return f"_nalu_{prefix}_{self.tmp_id}"

    def generate(self) -> str:
        self._emit_preamble()
        self._emit_user_types()
        for fn in self.checked.program.functions:
            self._emit_fn_decl(fn)
            self.emit("")
        self._emit_main()
        return "\n".join(self.lines) + "\n"

    def _print_fn_for(self, t: str) -> str:
        base = {INT: "nalu_print_i64", FLOAT: "nalu_print_f64", BOOL: "nalu_print_bool", STR: "nalu_print_str", TENSOR: "nalu_print_tensor"}
        if t in base:
            return base[t]
        return f"nalu_print_t_{_ident(t)}"

    def _emit_user_types(self) -> None:
        pf = "std::printf" if self.cpp else "printf"
        for en in self.checked.program.enums:
            ename = _ident(en.name)
            vals = ", ".join(f"NaluE_{ename}_{v} = {idx}" for idx, v in enumerate(en.variants))
            self.emit(f"typedef enum {{ {vals} }} {ename};")
            names = ", ".join(_c_str(v) for v in en.variants)
            self.emit(f"NALU_FN void nalu_print_t_{ename}({ename} v) {{")
            self.emit(f"    static const char *names[] = {{ {names} }};")
            self.emit(f'    {pf}("%s", names[(int)v]);')
            self.emit("}")
            self.emit("")
        for st in self.checked.program.structs:
            sname = _ident(st.name)
            if self.cpp:
                self.emit(f"struct {sname} {{")
            else:
                self.emit("typedef struct {")
            for f in st.fields:
                self.emit(f"    {self._ctype(f.type_name)} {_ident(f.name)};")
            self.emit("};" if self.cpp else f"}} {sname};")
            parg = f"const {sname} &v" if self.cpp else f"{sname} v"
            self.emit(f"NALU_FN void nalu_print_t_{sname}({parg}) {{")
            self.emit(f'    {pf}("{st.name} {{ ");')
            for idx, f in enumerate(st.fields):
                if idx > 0:
                    self.emit(f'    {pf}(", ");')
                self.emit(f'    {pf}("{f.name}: ");')
                self.emit(f"    {self._print_fn_for(f.type_name)}(v.{_ident(f.name)});")
            self.emit(f'    {pf}(" }}");')
            self.emit("}")
            self.emit("")

    def _emit_preamble(self) -> None:
        if self.cpp:
            self.emit("// Generated by NaluLang (C++17)")
            self.emit("#include <cmath>")
            self.emit("#include <cstdint>")
            self.emit("#include <cstdio>")
            self.emit("#include <cstdlib>")
            self.emit("#include <string>")
            if self.checked.uses_tensor:
                self.emit("#include <algorithm>")
                self.emit("#include <initializer_list>")
                self.emit("#include <vector>")
            if self.checked.uses_store:
                self.emit("#include <cctype>")
                self.emit("#include <fstream>")
            self.emit("")
            self.lines.append(_CPP_PRINT_HELPERS)
            self.emit("")
            if self.checked.uses_tensor:
                self.lines.append(_CPP_TENSOR_RUNTIME)
                self.emit("")
            if self.checked.uses_store:
                self.lines.append(_CPP_STORE_RUNTIME)
                self.emit("")
        else:
            self.emit("/* Generated by NaluLang (C99) */")
            self.emit("#include <math.h>")
            self.emit("#include <stdbool.h>")
            self.emit("#include <stdint.h>")
            self.emit("#include <stdio.h>")
            self.emit("#include <stdlib.h>")
            self.emit("#include <string.h>")
            if self.checked.uses_store:
                self.emit("#include <ctype.h>")
            self.emit("")
            self.lines.append(_C_PRINT_HELPERS)
            self.emit("")
            if self.checked.uses_str_concat:
                self.lines.append(_C_STR_CONCAT_HELPER)
                self.emit("")
            if self.checked.uses_store:
                self.lines.append(_C_STR_DUP_HELPER)
                self.emit("")
            if self.checked.uses_tensor:
                self.lines.append(_C_TENSOR_RUNTIME)
                self.emit("")
            if self.checked.uses_store:
                self.lines.append(_C_STORE_RUNTIME)
                self.emit("")

        # Scalar math and safe division helpers used across programs.
        self.emit("NALU_FN double nalu_relu_f64(double x) { return x > 0.0 ? x : 0.0; }")
        self.emit("NALU_FN double nalu_sigmoid_f64(double x) { return 1.0 / (1.0 + exp(-x)); }")
        self.emit("NALU_FN double nalu_mse_f64(double a, double b) { double d = a - b; return d * d; }")
        err_stream = "std::fprintf(stderr, \"NaluLang runtime error: cannot divide by zero.\\n\"); std::exit(1);" if self.cpp else "fprintf(stderr, \"NaluLang runtime error: cannot divide by zero.\\n\"); exit(1);"
        self.emit(f"NALU_FN double nalu_fdiv(double a, double b) {{ if (b == 0.0) {{ {err_stream} }} return a / b; }}")
        self.emit(f"NALU_FN int64_t nalu_idiv(int64_t a, int64_t b) {{ if (b == 0) {{ {err_stream} }} return a / b; }}")
        self.emit(f"NALU_FN int64_t nalu_imod(int64_t a, int64_t b) {{ if (b == 0) {{ {err_stream} }} return a % b; }}")
        self.emit("")

    def _collect_returned_vars(self, stmts: tuple[Stmt, ...]) -> set[str]:
        out: set[str] = set()
        for s in stmts:
            if isinstance(s, ReturnStmt) and isinstance(s.value, Var):
                out.add(s.value.name)
            elif isinstance(s, IfStmt):
                out |= self._collect_returned_vars(s.then_body)
                out |= self._collect_returned_vars(s.else_body)
            elif isinstance(s, (ForStmt, WhileStmt, TrainStmt)):
                out |= self._collect_returned_vars(s.body)
        return out

    def _emit_fn_decl(self, fn: FnDecl) -> None:
        sig = self.checked.fn_sigs[fn.name]
        ret = self._ctype(sig.return_type)
        params = ", ".join(
            f"{self._ctype(p.type_name, as_param=True)} {_ident(p.name)}" for p in fn.params
        ) or ("void" if not self.cpp else "")
        self.emit(f"static {ret} {_ident(fn.name)}({params}) {{")
        self.indent += 1
        prev_fn = self.current_fn_decl
        self.current_fn_decl = fn
        err_pf = "std::fprintf" if self.cpp else "fprintf"
        err_ex = "std::exit(1)" if self.cpp else "exit(1)"
        for req in fn.requires:
            cond = _strip_outer_parens(self._emit_expr(req))
            self.emit(
                f'if (!({cond})) {{ {err_pf}(stderr, "NaluLang contract error: precondition failed in \'{fn.name}\' (line {req.line}).\\n"); {err_ex}; }}'
            )
        prev_ret = self.returned_vars
        self.returned_vars = self._collect_returned_vars(fn.body)
        self._emit_block_stmts(fn.body)
        self.returned_vars = prev_ret
        self.current_fn_decl = prev_fn
        self.indent -= 1
        self.emit("}")

    def _emit_main(self) -> None:
        sig = "int main()" if self.cpp else "int main(void)"
        self.emit(f"{sig} {{")
        self.indent += 1
        self.returned_vars = set()
        if self.checked.program.body:
            self._emit_block_stmts(self.checked.program.body)
        elif "main" in self.checked.fn_sigs:
            self.emit(f"{_ident('main')}();")
        self.emit("return 0;")
        self.indent -= 1
        self.emit("}")

    def _emit_block_stmts(self, stmts: tuple[Stmt, ...]) -> None:
        owned_tensors: list[str] = []
        has_terminal_return = False
        for stmt in stmts:
            if isinstance(stmt, LetStmt) and self.checked.let_types[id(stmt)] == TENSOR:
                owned_tensors.append(stmt.name)
            if isinstance(stmt, ReturnStmt):
                has_terminal_return = True
            self._emit_stmt(stmt)
        if not self.cpp and owned_tensors and not has_terminal_return:
            for name in reversed(owned_tensors):
                if name not in self.returned_vars:
                    self.emit(f"nalu_tensor_free(&{_ident(name)});")

    def _emit_stmt(self, stmt: Stmt) -> None:
        if isinstance(stmt, LetStmt):
            t = self.checked.let_types[id(stmt)]
            val_code = self._emit_expr(stmt.value, want_type=t)
            if not self.cpp and t == TENSOR and isinstance(stmt.value, Var):
                val_code = f"nalu_tensor_clone({val_code})"
            self.emit(f"{self._ctype(t)} {_ident(stmt.name)} = {val_code};")
            return

        if isinstance(stmt, AssignStmt):
            name = _ident(stmt.name)
            target_t = self.checked.assign_types.get(id(stmt))
            val_t = self.checked.type_of(stmt.value)
            if stmt.op == "=":
                val_code = self._emit_expr(stmt.value, want_type=target_t)
                if not self.cpp and target_t == TENSOR:
                    if isinstance(stmt.value, Var):
                        val_code = f"nalu_tensor_clone({val_code})"
                    self.emit(f"nalu_tensor_replace(&{name}, {val_code});")
                else:
                    self.emit(f"{name} = {val_code};")
                return
            if stmt.op == "+=" and target_t == STR and not self.cpp:
                val_code = self._emit_expr(stmt.value)
                self.emit(f"{name} = nalu_str_concat({name}, {val_code});")
                return
            if target_t == TENSOR:
                if val_t == TENSOR:
                    rhs = self._emit_expr(stmt.value)
                    op_fn = {"+=": "nalu_t_add", "-=": "nalu_t_sub", "*=": "nalu_t_mul"}[stmt.op]
                    expr_code = f"{op_fn}({name}, {rhs})"
                else:
                    rhs = self._emit_expr(stmt.value, want_type=FLOAT)
                    if stmt.op == "*=":
                        expr_code = f"nalu_t_scale({name}, {rhs})"
                    elif stmt.op == "+=":
                        expr_code = f"nalu_t_shift({name}, {rhs})"
                    else:
                        expr_code = f"nalu_t_shift({name}, -({rhs}))"
                if self.cpp:
                    self.emit(f"{name} = {expr_code};")
                else:
                    self.emit(f"nalu_tensor_replace(&{name}, {expr_code});")
                return
            val_code = self._emit_expr(stmt.value, want_type=target_t)
            if stmt.op == "/=":
                self.emit(f"{name} = nalu_fdiv({name}, {val_code});")
            else:
                self.emit(f"{name} {stmt.op} {val_code};")
            return

        if isinstance(stmt, FieldAssignStmt):
            name = _ident(stmt.target)
            fld = _ident(stmt.field)
            target_t = self.checked.assign_types.get(id(stmt))
            val_code = self._emit_expr(stmt.value, want_type=target_t)
            if stmt.op == "/=":
                self.emit(f"{name}.{fld} = nalu_fdiv({name}.{fld}, {val_code});")
            elif stmt.op == "+=" and target_t == STR and not self.cpp:
                self.emit(f"{name}.{fld} = nalu_str_concat({name}.{fld}, {val_code});")
            else:
                self.emit(f"{name}.{fld} {stmt.op} {val_code};")
            return

        if isinstance(stmt, IndexAssignStmt):
            name = _ident(stmt.target)
            if len(stmt.indices) == 1:
                ptr = f"nalu_t_ptr1(&{name}, {self._emit_expr(stmt.indices[0])})"
            else:
                ptr = f"nalu_t_ptr2(&{name}, {self._emit_expr(stmt.indices[0])}, {self._emit_expr(stmt.indices[1])})"
            val_code = self._emit_expr(stmt.value, want_type=FLOAT)
            if stmt.op == "/=":
                pvar = self.fresh("el")
                self.emit(f"{{ double *{pvar} = {ptr}; *{pvar} = nalu_fdiv(*{pvar}, {val_code}); }}")
            else:
                self.emit(f"*({ptr}) {stmt.op} {val_code};")
            return

        if isinstance(stmt, IfStmt):
            cond = _strip_outer_parens(self._emit_expr(stmt.cond))
            self.emit(f"if ({cond}) {{")
            self.indent += 1
            self._emit_block_stmts(stmt.then_body)
            self.indent -= 1
            if stmt.else_body:
                self.emit("} else {")
                self.indent += 1
                self._emit_block_stmts(stmt.else_body)
                self.indent -= 1
            self.emit("}")
            return

        if isinstance(stmt, MatchStmt):
            subj_t = self.checked.type_of(stmt.subject)
            sv = self.fresh("match")
            self.emit("{")
            self.indent += 1
            self.emit(f"{self._ctype(subj_t)} {sv} = {self._emit_expr(stmt.subject)};")
            for idx, arm in enumerate(stmt.arms):
                if arm.pattern is None:
                    self.emit("else {" if idx > 0 else "{")
                else:
                    pat_code = self._emit_pattern(arm.pattern, subj_t)
                    cmp = f"strcmp({sv}, {pat_code}) == 0" if (subj_t == STR and not self.cpp) else f"{sv} == {pat_code}"
                    kw = "if" if idx == 0 else "else if"
                    self.emit(f"{kw} ({cmp}) {{")
                self.indent += 1
                self._emit_block_stmts(arm.body)
                self.indent -= 1
                self.emit("}")
            self.indent -= 1
            self.emit("}")
            return

        if isinstance(stmt, AssertStmt):
            cond = _strip_outer_parens(self._emit_expr(stmt.cond))
            err_pf = "std::fprintf" if self.cpp else "fprintf"
            err_ex = "std::exit(1)" if self.cpp else "exit(1)"
            if stmt.message is not None:
                m_expr = self._emit_expr(stmt.message)
                m_cstr = f"({m_expr}).c_str()" if self.cpp else m_expr
                self.emit(f'if (!({cond})) {{ {err_pf}(stderr, "NaluLang assertion failed (line {stmt.line}): %s\\n", {m_cstr}); {err_ex}; }}')
            else:
                self.emit(f'if (!({cond})) {{ {err_pf}(stderr, "NaluLang assertion failed (line {stmt.line}).\\n"); {err_ex}; }}')
            return

        if isinstance(stmt, ForStmt):
            var = _ident(stmt.var)
            start = self._emit_expr(stmt.start)
            end_var = self.fresh("end")
            end = self._emit_expr(stmt.end)
            self.emit("{")
            self.indent += 1
            self.emit(f"int64_t {end_var} = {end};")
            self.emit(f"for (int64_t {var} = {start}; {var} < {end_var}; {var}++) {{")
            self.indent += 1
            self._emit_block_stmts(stmt.body)
            self.indent -= 1
            self.emit("}")
            self.indent -= 1
            self.emit("}")
            return

        if isinstance(stmt, WhileStmt):
            cond = _strip_outer_parens(self._emit_expr(stmt.cond))
            self.emit(f"while ({cond}) {{")
            self.indent += 1
            self._emit_block_stmts(stmt.body)
            self.indent -= 1
            self.emit("}")
            return

        if isinstance(stmt, TrainStmt):
            steps_var = self.fresh("steps")
            lr_var = self.fresh("lr")
            steps_code = self._emit_expr(stmt.steps)
            lr_code = self._emit_expr(stmt.lr, want_type=FLOAT)
            self.emit("{")
            self.indent += 1
            self.emit(f"int64_t {steps_var} = {steps_code};")
            self.emit(f"double {lr_var} = {lr_code};")
            self.emit(f"const double lr = {lr_var};")
            self.emit("(void)lr;")
            self.emit(f"for (int64_t step = 0; step < {steps_var}; step++) {{")
            self.indent += 1
            self._emit_block_stmts(stmt.body)
            self.indent -= 1
            self.emit("}")
            self.indent -= 1
            self.emit("}")
            return

        if isinstance(stmt, ReturnStmt):
            if stmt.value is None:
                self.emit("return;")
            else:
                fn_decl = self.current_fn_decl
                sig = self.checked.fn_sigs[fn_decl.name] if fn_decl else None
                want = sig.return_type if sig else None
                val = self._emit_expr(stmt.value, want_type=want)
                if fn_decl and fn_decl.ensures and sig:
                    err_pf = "std::fprintf" if self.cpp else "fprintf"
                    err_ex = "std::exit(1)" if self.cpp else "exit(1)"
                    self.emit("{")
                    self.indent += 1
                    self.emit(f"{self._ctype(sig.return_type)} result = {val};")
                    for ens in fn_decl.ensures:
                        ec = _strip_outer_parens(self._emit_expr(ens))
                        self.emit(
                            f'if (!({ec})) {{ {err_pf}(stderr, "NaluLang contract error: postcondition failed in \'{fn_decl.name}\' (line {ens.line}).\\n"); {err_ex}; }}'
                        )
                    self.emit("return result;")
                    self.indent -= 1
                    self.emit("}")
                else:
                    self.emit(f"return {val};")
            return

        if isinstance(stmt, BreakStmt):
            self.emit("break;")
            return

        if isinstance(stmt, ContinueStmt):
            self.emit("continue;")
            return

        if isinstance(stmt, PrintStmt):
            for idx, arg in enumerate(stmt.args):
                if idx > 0:
                    self.emit('printf(" ");' if not self.cpp else 'std::printf(" ");')
                at = self.checked.type_of(arg)
                ac = self._emit_expr(arg)
                self.emit(f"{self._print_fn_for(at)}({ac});")
            self.emit('printf("\\n");' if not self.cpp else 'std::printf("\\n");')
            return

        if isinstance(stmt, StoreSaveStmt):
            sn = self._emit_expr(stmt.store_name)
            k = self._emit_expr(stmt.key)
            v = self._emit_expr(stmt.value)
            self.emit(f"nalu_store_save({sn}, {k}, {v});")
            return

        if isinstance(stmt, ExprStmt):
            self.emit(f"{self._emit_expr(stmt.expr)};")
            return

    def _emit_index_offset(self, target_code: str, indices: tuple[Expr, ...]) -> str:
        if len(indices) == 1:
            return self._emit_expr(indices[0])
        r = self._emit_expr(indices[0])
        c = self._emit_expr(indices[1])
        return f"({r}) * {target_code}.cols + ({c})"

    def _emit_list_tensor(self, lst: ListLit) -> str:
        if isinstance(lst.items[0], ListLit):
            rows = len(lst.items)
            cols = len(lst.items[0].items)
            flat: list[str] = []
            for row in lst.items:
                assert isinstance(row, ListLit)
                for item in row.items:
                    flat.append(self._emit_expr(item, want_type=FLOAT))
        else:
            rows = 1
            cols = len(lst.items)
            flat = [self._emit_expr(item, want_type=FLOAT) for item in lst.items]
        vals = ", ".join(flat)
        if self.cpp:
            return f"NaluTensor({rows}, {cols}, {{{vals}}})"
        return f"nalu_from_array({rows}, {cols}, (const double[]){{{vals}}})"

    def _emit_expr(self, expr: Expr, *, want_type: str | None = None) -> str:
        t = self.checked.type_of(expr)
        code = self._emit_expr_raw(expr)
        if want_type == FLOAT and t == INT:
            return f"static_cast<double>({code})" if self.cpp else f"(double)({code})"
        return code

    def _emit_expr_raw(self, expr: Expr) -> str:
        if isinstance(expr, IntLit):
            return f"INT64_C({expr.value})"
        if isinstance(expr, FloatLit):
            return _c_float(expr.value)
        if isinstance(expr, BoolLit):
            return "true" if expr.value else "false"
        if isinstance(expr, StrLit):
            lit = _c_str(expr.value)
            return f"std::string({lit})" if self.cpp else lit
        if isinstance(expr, ListLit):
            return self._emit_list_tensor(expr)
        if isinstance(expr, StructLit):
            st = self.checked.structs[expr.struct_name]
            by_name = dict(expr.fields)
            ordered = [self._emit_expr(by_name[f.name], want_type=f.type_name) for f in st.fields]
            sname = _ident(st.name)
            return f"{sname}{{{', '.join(ordered)}}}" if self.cpp else f"({sname}){{{', '.join(ordered)}}}"
        if isinstance(expr, EnumVariantExpr):
            return f"NaluE_{_ident(expr.enum_name)}_{expr.variant}"
        if isinstance(expr, FieldExpr):
            if isinstance(expr.target, Var) and expr.target.name in self.checked.enums and self.checked.expr_types.get(id(expr)) == expr.target.name:
                return f"NaluE_{_ident(expr.target.name)}_{expr.field}"
            return f"({self._emit_expr(expr.target)}).{_ident(expr.field)}"
        if isinstance(expr, MatchExpr):
            return self._emit_match_expr(expr)
        if isinstance(expr, Var):
            return _ident(expr.name)

        if isinstance(expr, UnaryOp):
            ot = self.checked.type_of(expr.operand)
            inner = self._emit_expr(expr.operand)
            if expr.op == "not":
                return f"(!({inner}))"
            if ot == TENSOR:
                return f"nalu_t_scale({inner}, -1.0)"
            return f"(-({inner}))"

        if isinstance(expr, BinaryOp):
            lt = self.checked.type_of(expr.left)
            rt = self.checked.type_of(expr.right)
            op = expr.op
            if op == "and":
                return f"({self._emit_expr(expr.left)} && {self._emit_expr(expr.right)})"
            if op == "or":
                return f"({self._emit_expr(expr.left)} || {self._emit_expr(expr.right)})"
            if op in ("==", "!=") and lt == STR and rt == STR and not self.cpp:
                cmp = "==" if op == "==" else "!="
                return f"(strcmp({self._emit_expr(expr.left)}, {self._emit_expr(expr.right)}) {cmp} 0)"
            if op == "+" and lt == STR and rt == STR:
                l = self._emit_expr(expr.left)
                r = self._emit_expr(expr.right)
                return f"({l} + {r})" if self.cpp else f"nalu_str_concat({l}, {r})"
            if lt == TENSOR or rt == TENSOR:
                l = self._emit_expr(expr.left)
                r = self._emit_expr(expr.right)
                if lt == TENSOR and rt == TENSOR:
                    fn = {"+": "nalu_t_add", "-": "nalu_t_sub", "*": "nalu_t_mul"}[op]
                    return f"{fn}({l}, {r})"
                if lt == TENSOR:
                    rf = self._emit_expr(expr.right, want_type=FLOAT)
                    if op == "*":
                        return f"nalu_t_scale({l}, {rf})"
                    if op == "/":
                        return f"nalu_t_scale({l}, nalu_fdiv(1.0, {rf}))"
                    if op == "+":
                        return f"nalu_t_shift({l}, {rf})"
                    if op == "-":
                        return f"nalu_t_shift({l}, -({rf}))"
                else:
                    lf = self._emit_expr(expr.left, want_type=FLOAT)
                    if op == "*":
                        return f"nalu_t_scale({r}, {lf})"
                    if op == "+":
                        return f"nalu_t_shift({r}, {lf})"
                    if op == "-":
                        return f"nalu_t_rsub({lf}, {r})"
            if op == "/":
                l = self._emit_expr(expr.left, want_type=FLOAT)
                r = self._emit_expr(expr.right, want_type=FLOAT)
                return f"nalu_fdiv({l}, {r})"
            if op == "//":
                return f"nalu_idiv({self._emit_expr(expr.left)}, {self._emit_expr(expr.right)})"
            if op == "%":
                return f"nalu_imod({self._emit_expr(expr.left)}, {self._emit_expr(expr.right)})"
            if op in ("+", "-", "*") and (lt == FLOAT or rt == FLOAT):
                l = self._emit_expr(expr.left, want_type=FLOAT)
                r = self._emit_expr(expr.right, want_type=FLOAT)
                return f"({l} {op} {r})"
            return f"({self._emit_expr(expr.left)} {op} {self._emit_expr(expr.right)})"

        if isinstance(expr, IndexExpr):
            tc = self._emit_expr(expr.target)
            if len(expr.indices) == 1:
                return f"nalu_t_get1({tc}, {self._emit_expr(expr.indices[0])})"
            return f"nalu_t_get2({tc}, {self._emit_expr(expr.indices[0])}, {self._emit_expr(expr.indices[1])})"

        if isinstance(expr, StoreFindExpr):
            sn = self._emit_expr(expr.store_name)
            q = self._emit_expr(expr.query)
            return f"nalu_store_find({sn}, {q})"

        if isinstance(expr, Call):
            return self._emit_call(expr)

        raise AssertionError(f"Unhandled expr: {expr}")

    def _emit_pattern(self, pat: Expr, subj_t: str) -> str:
        if subj_t in self.checked.enums and isinstance(pat, Var) and pat.name in self.checked.enums[subj_t].variants:
            return f"NaluE_{_ident(subj_t)}_{pat.name}"
        return self._emit_expr(pat)

    def _emit_match_expr(self, expr: MatchExpr) -> str:
        subj_t = self.checked.type_of(expr.subject)
        res_t = self.checked.type_of(expr)
        subj = self._emit_expr(expr.subject)
        # Build nested ternary from the end so last arm (wildcard or final enum variant) is the else.
        last = expr.arms[-1]
        assert last.value_expr is not None
        acc = self._emit_expr(last.value_expr, want_type=res_t)
        for arm in reversed(expr.arms[:-1]):
            assert arm.value_expr is not None
            val = self._emit_expr(arm.value_expr, want_type=res_t)
            if arm.pattern is None:
                acc = val
            else:
                pat = self._emit_pattern(arm.pattern, subj_t)
                cmp = f"(strcmp({subj}, {pat}) == 0)" if (subj_t == STR and not self.cpp) else f"(({subj}) == ({pat}))"
                acc = f"({cmp} ? ({val}) : ({acc}))"
        return acc

    def _emit_call(self, call: Call) -> str:
        name = call.name
        args = call.args
        if name in ("zeros", "ones"):
            fn = f"nalu_{name}"
            if len(args) == 1:
                return f"{fn}(1, {self._emit_expr(args[0])})"
            return f"{fn}({self._emit_expr(args[0])}, {self._emit_expr(args[1])})"
        if name in ("vec", "matrix"):
            return self._emit_expr(args[0])
        if name == "dot":
            return f"nalu_dot({self._emit_expr(args[0])}, {self._emit_expr(args[1])})"
        if name == "matmul":
            return f"nalu_matmul({self._emit_expr(args[0])}, {self._emit_expr(args[1])})"
        if name == "_nalu_matmul_relu":
            return f"nalu_matmul_relu({self._emit_expr(args[0])}, {self._emit_expr(args[1])})"
        if name == "_nalu_matmul_sigmoid":
            return f"nalu_matmul_sigmoid({self._emit_expr(args[0])}, {self._emit_expr(args[1])})"
        if name == "linear_relu":
            return f"nalu_linear_relu({self._emit_expr(args[0])}, {self._emit_expr(args[1])}, {self._emit_expr(args[2])})"
        if name == "softmax":
            return f"nalu_softmax({self._emit_expr(args[0])})"
        if name == "rmsnorm":
            return f"nalu_rmsnorm({self._emit_expr(args[0])})"
        if name == "quantize":
            return f"nalu_quantize({self._emit_expr(args[0])}, {self._emit_expr(args[1])})"
        if name == "qmatmul":
            return f"nalu_qmatmul({self._emit_expr(args[0])}, {self._emit_expr(args[1])})"
        if name == "relu":
            if self.checked.type_of(args[0]) == TENSOR:
                return f"nalu_relu_t({self._emit_expr(args[0])})"
            return f"nalu_relu_f64({self._emit_expr(args[0], want_type=FLOAT)})"
        if name == "sigmoid":
            if self.checked.type_of(args[0]) == TENSOR:
                return f"nalu_sigmoid_t({self._emit_expr(args[0])})"
            return f"nalu_sigmoid_f64({self._emit_expr(args[0], want_type=FLOAT)})"
        if name == "mse":
            if self.checked.type_of(args[0]) == TENSOR:
                return f"nalu_mse_t({self._emit_expr(args[0])}, {self._emit_expr(args[1])})"
            return f"nalu_mse_f64({self._emit_expr(args[0], want_type=FLOAT)}, {self._emit_expr(args[1], want_type=FLOAT)})"
        if name in ("sum", "mean"):
            return f"nalu_{name}({self._emit_expr(args[0])})"
        if name == "len":
            if self.checked.type_of(args[0]) == STR:
                inner = self._emit_expr(args[0])
                return f"static_cast<int64_t>({inner}.size())" if self.cpp else f"(int64_t)strlen({inner})"
            return f"({self._emit_expr(args[0])}.size)"
        if name == "rows":
            return f"({self._emit_expr(args[0])}.rows)"
        if name == "cols":
            return f"({self._emit_expr(args[0])}.cols)"
        if name == "abs":
            return f"fabs({self._emit_expr(args[0], want_type=FLOAT)})"
        if name in ("sqrt", "exp", "log"):
            return f"{name}({self._emit_expr(args[0], want_type=FLOAT)})"
        if name == "min":
            a = self._emit_expr(args[0])
            b = self._emit_expr(args[1])
            return f"(({a}) < ({b}) ? ({a}) : ({b}))"
        if name == "max":
            a = self._emit_expr(args[0])
            b = self._emit_expr(args[1])
            return f"(({a}) > ({b}) ? ({a}) : ({b}))"
        if name == "float":
            return self._emit_expr(args[0], want_type=FLOAT)
        if name == "int":
            inner = self._emit_expr(args[0])
            return f"static_cast<int64_t>({inner})" if self.cpp else f"(int64_t)({inner})"

        # User-defined function.
        sig = self.checked.fn_sigs[name]
        rendered = [
            self._emit_expr(arg, want_type=pt)
            for arg, pt in zip(args, sig.param_types)
        ]
        return f"{_ident(name)}({', '.join(rendered)})"


def emit_c(checked: CheckResult, *, cpp: bool = False) -> str:
    """Emit clean C99 (cpp=False) or C++17 (cpp=True) source from a checked AST."""
    return _CEmitter(checked, cpp=cpp).generate()
