#pragma once

#include <algorithm>
#include <cmath>
#include <cstddef>
#include <cstdint>

namespace esphome::esp_audio_stack {

/// Fixed chain of biquad filters for mono playback. Coefficients are worked
/// out at build time. process() and reset() belong to the audio task; add()
/// and set_peak_gain() only run during setup.
class SpeakerEq {
 public:
  static constexpr size_t MAX_FILTERS = 8;

  void add(float b0, float b1, float b2, float a1, float a2) {
    if (this->count_ < MAX_FILTERS)
      this->filters_[this->count_++] = Biquad{b0, b1, b2, a1, a2, 0.0f, 0.0f};
  }
  /// Highest gain of the whole chain at any frequency, as a linear factor.
  void set_peak_gain(float gain) { this->peak_gain_ = std::max(gain, 1.0f); }
  size_t size() const { return this->count_; }

  void reset() {
    for (size_t f = 0; f < this->count_; f++)
      this->filters_[f].s1 = this->filters_[f].s2 = 0.0f;
  }

  /// volume_q31 is the volume the samples already carry. Boosts use the room
  /// it leaves; the whole signal is lowered only when that is not enough.
  void process(int16_t *samples, size_t count, int32_t volume_q31) {
    const float volume = static_cast<float>(volume_q31) / 2147483648.0f;
    const float scale = 1.0f / std::max(1.0f, volume * this->peak_gain_);
    float block[BLOCK];
    while (count > 0) {
      const size_t n = std::min(count, BLOCK);
      for (size_t i = 0; i < n; i++)
        block[i] = samples[i] * scale;
      for (size_t f = 0; f < this->count_; f++)
        this->filters_[f].run(block, n);
      for (size_t i = 0; i < n; i++) {
        const float v = std::clamp(block[i], -32768.0f, 32767.0f);
        samples[i] = static_cast<int16_t>(v < 0.0f ? v - 0.5f : v + 0.5f);
      }
      samples += n;
      count -= n;
    }
  }

 protected:
  static constexpr size_t BLOCK = 32;

  struct Biquad {
    float b0, b1, b2, a1, a2, s1, s2;
    void run(float *x, size_t n) {
      float z1 = this->s1, z2 = this->s2;
      for (size_t i = 0; i < n; i++) {
        const float in = x[i];
        const float out = this->b0 * in + z1;
        z1 = this->b1 * in - this->a1 * out + z2;
        z2 = this->b2 * in - this->a2 * out;
        x[i] = out;
      }
      this->s1 = z1;
      this->s2 = z2;
    }
  };

  Biquad filters_[MAX_FILTERS]{};
  size_t count_{0};
  float peak_gain_{1.0f};
};

}  // namespace esphome::esp_audio_stack
