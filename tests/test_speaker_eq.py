"""speaker_eq: coefficients, the filter code itself, and settings checks."""

import importlib.util
import math
from pathlib import Path
import subprocess

import pytest

ROOT = Path(__file__).resolve().parents[1]
STACK = ROOT / "esphome/components/esp_audio_stack"
RATE = 48000

spec = importlib.util.spec_from_file_location("speaker_eq", STACK / "speaker_eq.py")
speaker_eq = importlib.util.module_from_spec(spec)
spec.loader.exec_module(speaker_eq)


def db(gain):
    return 20 * math.log10(gain)


@pytest.mark.parametrize(
    "kind, q, gain, low, at, high",
    [
        ("high_pass", 0.7071, 0, -80, -3.01, 0),
        ("low_pass", 0.7071, 0, 0, -3.01, -60),
        ("peak", 1.0, 4.5, 0, 4.5, 0),
        ("peak", 0.7, -3.3, 0, -3.3, 0),
        ("low_shelf", 0.7, 5, 5, 2.5, 0),
        ("high_shelf", 0.7, -4, 0, -2, -4),
    ],
)
def test_filter_shapes(kind, q, gain, low, at, high):
    f = [speaker_eq.biquad(kind, 1000, q, gain, RATE)]
    assert db(speaker_eq.response(f, 10, RATE)) == pytest.approx(low, abs=0.1)
    assert db(speaker_eq.response(f, 1000, RATE)) == pytest.approx(at, abs=0.05)
    top = db(speaker_eq.response(f, 23500, RATE))
    assert top < high if kind == "low_pass" else top == pytest.approx(high, abs=0.1)


def test_filter_code_matches_the_design(tmp_path):
    chain = [
        speaker_eq.biquad(*f, RATE)
        for f in [("high_pass", 90, 0.7, 0), ("low_shelf", 240, 0.7, 5), ("peak", 7500, 1, 4.5)]
    ]
    peak = speaker_eq.peak_gain(chain, RATE)
    add = "".join("eq.add(%rf, %rf, %rf, %rf, %rf);" % c for c in chain)
    expected = {f: speaker_eq.response(chain, f, RATE) for f in (60, 100, 240, 1000, 7500, 15000)}
    source = tmp_path / "eq.cpp"
    source.write_text(
        '#include "speaker_eq.h"\n#include <cstdio>\n#include <cstdlib>\n#include <vector>\n'
        "using esphome::esp_audio_stack::SpeakerEq;\n"
        "static double tone(SpeakerEq &eq, double f, double amp, int32_t volume, int *top) {\n"
        "  std::vector<int16_t> x(48000);\n"
        "  for (int i = 0; i < 48000; i++) x[i] = lround(amp * sin(2 * M_PI * f * i / 48000));\n"
        "  eq.reset();\n"
        "  for (int i = 0; i < 48000; i += 512) eq.process(&x[i], std::min(512, 48000 - i), volume);\n"
        "  double s = 0; *top = 0;\n"
        "  for (int i = 24000; i < 48000; i++) { s += double(x[i]) * x[i]; *top = std::max(*top, abs(int(x[i]))); }\n"
        "  return sqrt(s / 24000 * 2) / amp;\n}\n"
        "int main() { SpeakerEq eq; int top; " + add + f"eq.set_peak_gain({peak!r}f);\n"
        + "".join(f'printf("{f} %.6f\\n", tone(eq, {f}, 8000, INT32_MAX / 4, &top));\n' for f in expected)
        # Full volume, full scale, at the boosted frequency: lowered, not clipped.
        + 'double g = tone(eq, 7500, 32000, INT32_MAX, &top); printf("full %.6f %d\\n", g, top);\n'
        # A step far over full scale saturates instead of wrapping around.
        + 'std::vector<int16_t> y(4800, 0); eq.reset(); for (int i = 0; i < 4800; i++) y[i] = (i / 100) % 2 ? 32767 : -32768;\n'
        "eq.process(y.data(), 4800, 0); int bad = 0; for (int i = 150; i < 4800; i += 100) bad += ((i / 100) % 2 ? 1 : -1) * y[i - 40] <= 0;\n"
        'printf("wrapped %d\\n", bad);\n'
        "eq.reset(); int16_t z[8] = {}; eq.process(z, 8, INT32_MAX); int left = 0; for (int16_t v : z) left += v != 0;\n"
        'printf("left %d\\n", left); }\n'
    )
    binary = tmp_path / "eq"
    subprocess.run(
        ["g++", "-std=c++17", "-O2", "-fsanitize=undefined,address", "-fno-sanitize-recover=all",
         "-I", str(STACK), str(source), "-o", str(binary)], check=True)
    out = dict(line.split(" ", 1) for line in subprocess.run(
        [str(binary)], capture_output=True, text=True, check=True).stdout.splitlines())
    for f, gain in expected.items():
        assert db(float(out[str(f)])) == pytest.approx(db(gain), abs=0.05)
    gain, top = out["full"].split()
    assert int(top) < 32767
    assert db(float(gain)) == pytest.approx(db(expected[7500] / peak), abs=0.05)
    assert out["wrapped"] == "0" and out["left"] == "0"


@pytest.mark.parametrize("frequency", [20, 330, 1000, 10000, 20000])
@pytest.mark.parametrize("q", [0.1, 1, 20])
def test_peak_gain_finds_narrow_peaks(frequency, q):
    f = [speaker_eq.biquad("peak", frequency, q, 15, RATE)]
    assert db(speaker_eq.peak_gain(f, RATE)) == pytest.approx(15, abs=0.05)


def test_reference_is_taken_after_the_eq():
    code = (STACK / "audio_pipeline.cpp").read_text()
    tx = code[code.index("void ESPAudioStack::process_tx_path_(") :]
    assert tx.index("speaker_eq_.process(") < tx.index("format_tx_frame_(") < tx.index("save_tx_reference_(")


def test_settings_checks():
    pytest.importorskip("esphome")
    import esphome.config_validation as cv
    import importlib

    import esphome.components as components

    components.__path__.append(str(ROOT / "esphome/components"))
    stack = importlib.import_module("esphome.components.esp_audio_stack")
    schema = stack.SPEAKER_EQ_FILTER_SCHEMA
    ok = schema({"type": "peak", "frequency": "7.5kHz", "gain": "4.5dB"})
    assert ok["frequency"] == 7500 and ok["gain"] == 4.5 and ok["q"] == 0.7
    for bad in (
        {"type": "peak", "frequency": 1000},
        {"type": "high_pass", "frequency": 90, "gain": 3},
        {"type": "peak", "frequency": 1000, "gain": 30},
        {"type": "notch", "frequency": 1000, "gain": 3},
    ):
        with pytest.raises(cv.Invalid):
            schema(bad)
    with pytest.raises(cv.Invalid):
        stack._validate_speaker_eq({"sample_rate": 16000, "speaker_eq": [ok]})
