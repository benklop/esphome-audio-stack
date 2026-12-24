#pragma once

#include <algorithm>
#include <atomic>
#include <cmath>
#include <cstddef>
#include <cstdint>
#include <cstdlib>

namespace esphome::esp_audio_stack {

/// Telemetry-only view of how well the processor removes the speaker echo.
/// Sums levels over a log interval, split by whether the reference carries
/// audio, and measures how far the echo lags the reference at the mic input. The lag is
/// the best match of the first 100 ms of sound after a quiet spell, so play
/// something broadband (a chirp); a steady tone matches at every period.
/// add_frame() and reset_interval() belong to the audio task, search_lag() to
/// the main loop; capture_ready_ hands the frozen history between them.
struct EchoProbe {
  static constexpr int32_t REF_ACTIVE_PEAK = 200;
  static constexpr uint32_t ARM_QUIET_SAMPLES = 8000;  // 500 ms at 16 kHz
  static constexpr int32_t MATCH_SAMPLES = 1600;       // length of reference that is matched
  static constexpr int32_t MIN_LAG = -1600;
  static constexpr int32_t MAX_LAG = 3200;
  static constexpr int32_t HISTORY = 8192;  // power of two, holds MIN_LAG..MATCH+MAX_LAG plus a frame

  struct Level {
    double sum{0};
    uint32_t samples{0};
    void add(const int16_t *data, size_t count, size_t stride) {
      int64_t acc = 0;
      for (size_t i = 0; i < count; i++) {
        const int32_t v = data[i * stride];
        acc += v * v;
      }
      this->sum += static_cast<double>(acc);
      this->samples += count;
    }
    float dbfs() const {
      if (this->samples == 0 || this->sum <= 0)
        return -120.0f;
      return static_cast<float>(10.0 * std::log10(this->sum / this->samples / (32768.0 * 32768.0)));
    }
  };

  Level mic_play, ref_play, out_play, mic_quiet, out_quiet;
  int32_t mic_peak{0};

  /// mic is interleaved; only the first channel is measured.
  void add_frame(const int16_t *mic, size_t mic_stride, const int16_t *ref, size_t in_samples, const int16_t *out,
                 size_t out_samples) {
    const int32_t ref_peak = peak_(ref, in_samples, 1);
    const int32_t frame_mic_peak = peak_(mic, in_samples, mic_stride);
    this->mic_peak = std::max(this->mic_peak, frame_mic_peak);
    if (ref_peak >= REF_ACTIVE_PEAK) {
      this->mic_play.add(mic, in_samples, mic_stride);
      this->ref_play.add(ref, in_samples, 1);
      this->out_play.add(out, out_samples, 1);
    } else {
      this->mic_quiet.add(mic, in_samples, mic_stride);
      this->out_quiet.add(out, out_samples, 1);
    }
    this->record_(mic, mic_stride, ref, in_samples, ref_peak);
  }

  /// Clears the interval sums; a lag capture continues across intervals.
  void reset_interval() {
    this->mic_play = this->ref_play = this->out_play = this->mic_quiet = this->out_quiet = Level{};
    this->mic_peak = 0;
  }

  /// History storage for both signals: 2 * HISTORY samples. Set before audio starts.
  void set_history(int16_t *storage) {
    this->ref_history_ = storage;
    this->mic_history_ = storage == nullptr ? nullptr : storage + HISTORY;
  }

  /// Advances a pending search by up to max_lags. Returns true once per
  /// capture with the best lag (mic behind reference) and its normalised
  /// correlation, 0..1.
  bool search_lag(int32_t max_lags, int32_t *lag, float *match) {
    if (!this->capture_ready_.load(std::memory_order_acquire))
      return false;
    if (this->next_lag_ == MIN_LAG)
      this->best_match_ = 0.0f;
    for (int32_t n = 0; n < max_lags && this->next_lag_ <= MAX_LAG; n++, this->next_lag_++) {
      const float value = this->correlate_(this->next_lag_);
      if (value > this->best_match_) {
        this->best_match_ = value;
        this->best_lag_ = this->next_lag_;
      }
    }
    if (this->next_lag_ <= MAX_LAG)
      return false;
    *lag = this->best_lag_;
    *match = this->best_match_;
    this->next_lag_ = MIN_LAG;
    this->capture_ready_.store(false, std::memory_order_release);
    return true;
  }

 protected:
  static int32_t peak_(const int16_t *data, size_t count, size_t stride) {
    int32_t peak = 0;
    for (size_t i = 0; i < count; i++)
      peak = std::max(peak, std::abs(static_cast<int32_t>(data[i * stride])));
    return peak;
  }

  void record_(const int16_t *mic, size_t mic_stride, const int16_t *ref, size_t count, int32_t ref_peak) {
    if (this->ref_history_ == nullptr || this->capture_ready_.load(std::memory_order_acquire)) {
      this->quiet_samples_ = 0;
      this->recorded_ = 0;
      this->remaining_ = -1;
      return;
    }
    for (size_t i = 0; i < count; i++) {
      const uint32_t at = (this->position_ + i) & (HISTORY - 1);
      this->ref_history_[at] = ref[i];
      this->mic_history_[at] = mic[i * mic_stride];
    }
    this->position_ += count;
    this->recorded_ = std::min<uint32_t>(this->recorded_ + count, HISTORY);
    if (this->remaining_ >= 0) {
      this->remaining_ -= static_cast<int32_t>(count);
      if (this->remaining_ < 0)
        this->capture_ready_.store(true, std::memory_order_release);
      return;
    }
    if (ref_peak < REF_ACTIVE_PEAK) {
      this->quiet_samples_ += count;
      return;
    }
    if (this->quiet_samples_ >= ARM_QUIET_SAMPLES && this->recorded_ >= count - MIN_LAG) {
      this->start_ = this->position_ - count;
      // This frame is already recorded; waiting longer overwrites the lags before it.
      this->remaining_ = MATCH_SAMPLES + MAX_LAG - static_cast<int32_t>(count);
    }
    this->quiet_samples_ = 0;
  }

  float correlate_(int32_t lag) const {
    int64_t cross = 0, ref_energy = 0, mic_energy = 0;
    for (int32_t i = 0; i < MATCH_SAMPLES; i++) {
      const int32_t r = this->ref_history_[(this->start_ + i) & (HISTORY - 1)];
      const int32_t m = this->mic_history_[(this->start_ + i + lag) & (HISTORY - 1)];
      cross += r * m;
      ref_energy += r * r;
      mic_energy += m * m;
    }
    if (ref_energy == 0 || mic_energy == 0)
      return 0.0f;
    // The echo may arrive inverted.
    return std::abs(static_cast<float>(cross)) /
           std::sqrt(static_cast<float>(ref_energy) * static_cast<float>(mic_energy));
  }

  int16_t *ref_history_{nullptr};
  int16_t *mic_history_{nullptr};
  std::atomic<bool> capture_ready_{false};
  uint32_t position_{0};
  uint32_t start_{0};
  uint32_t recorded_{0};
  uint32_t quiet_samples_{0};
  int32_t remaining_{-1};
  int32_t next_lag_{MIN_LAG};
  int32_t best_lag_{0};
  float best_match_{0.0f};
};

}  // namespace esphome::esp_audio_stack
