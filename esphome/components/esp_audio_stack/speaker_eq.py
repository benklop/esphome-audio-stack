"""Biquad coefficients for speaker_eq (Audio EQ Cookbook, R. Bristow-Johnson)."""

import cmath
import math


def biquad(kind, frequency, q, gain, rate):
    """Return b0, b1, b2, a1, a2 with a0 normalised to 1."""
    a = 10 ** (gain / 40)
    w = 2 * math.pi * frequency / rate
    c = math.cos(w)
    alpha = math.sin(w) / (2 * q)
    r = 2 * math.sqrt(a) * alpha
    if kind == "high_pass":
        b = ((1 + c) / 2, -(1 + c), (1 + c) / 2)
        d = (1 + alpha, -2 * c, 1 - alpha)
    elif kind == "low_pass":
        b = ((1 - c) / 2, 1 - c, (1 - c) / 2)
        d = (1 + alpha, -2 * c, 1 - alpha)
    elif kind == "peak":
        b = (1 + alpha * a, -2 * c, 1 - alpha * a)
        d = (1 + alpha / a, -2 * c, 1 - alpha / a)
    else:
        s = {"low_shelf": 1, "high_shelf": -1}[kind]
        b = (
            a * ((a + 1) - s * (a - 1) * c + r),
            s * 2 * a * ((a - 1) - s * (a + 1) * c),
            a * ((a + 1) - s * (a - 1) * c - r),
        )
        d = (
            (a + 1) + s * (a - 1) * c + r,
            -s * 2 * ((a - 1) + s * (a + 1) * c),
            (a + 1) + s * (a - 1) * c - r,
        )
    return tuple(v / d[0] for v in (*b, *d[1:]))


def response(filters, frequency, rate):
    """Linear gain of a chain of biquad() results at one frequency."""
    z = cmath.exp(-2j * math.pi * frequency / rate)
    gain = 1.0
    for b0, b1, b2, a1, a2 in filters:
        gain *= abs((b0 + b1 * z + b2 * z * z) / (1 + a1 * z + a2 * z * z))
    return gain


def peak_gain(filters, rate):
    """Highest gain of the chain between 10 Hz and half the sample rate."""
    steps = 600
    top = rate / 2 * 0.999
    return max(response(filters, 10 * (top / 10) ** (i / steps), rate) for i in range(steps + 1))
