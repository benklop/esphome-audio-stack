"""Every speaker frame the mixer wrote must be reported exactly once."""

from pathlib import Path
import re
import shutil
import subprocess

import pytest

SOURCE = Path(__file__).resolve().parents[1] / "esphome/components/esp_audio_stack/esp_audio_stack.cpp"
FUNCTIONS = ("service_speaker_reset_", "drain_tx_completion_events_", "report_lost_speaker_frames_")

PRELUDE = r"""
#undef NDEBUG
#include <algorithm>
#include <atomic>
#include <cassert>
#include <cstddef>
#include <cstdint>
#include <deque>
#include <memory>
#define ESP_LOGD(...)
#define ESP_LOGW(...)
#define pdTRUE 1
template<typename T> int xQueueReceive(std::deque<T> *q,T *out,int){
 if(q->empty())return 0;*out=q->front();q->pop_front();return pdTRUE;}
int64_t esp_timer_get_time(){return 0;}
struct TxCompletionRecord{uint32_t real_frames{0};uint32_t trailing_silence_frames{0};};
struct Ring{size_t bytes=0;size_t available(){return bytes;}void reset(){bytes=0;}};
struct ESPAudioStack{
 std::atomic<bool> tx_completion_tracking_active_{true},request_speaker_reset_{false};
 std::atomic<uint32_t> tx_completion_pending_real_records_{0},tx_completion_idle_event_drops_{0};
 bool tx_completion_desync_=false;uint32_t speaker_frames_unreported_=0,sample_rate_=48000;
 size_t speaker_output_callback_count_=1;uint64_t reported=0;
 std::deque<int64_t> events;std::deque<TxCompletionRecord> records;
 std::deque<int64_t> *tx_completion_event_queue_=&events;
 std::deque<TxCompletionRecord> *tx_completion_record_queue_=&records;
 std::unique_ptr<Ring> speaker_buffer_=std::make_unique<Ring>();
 unsigned get_speaker_channels(){return 1;}
 void fail_tx_completion_tracking_(const char*){tx_completion_tracking_active_=false;}
 void dispatch_speaker_output_callbacks_(uint32_t n,int64_t){reported+=n;}
 void write(uint32_t frames){speaker_frames_unreported_+=frames;records.push_back({frames,0});
  ++tx_completion_pending_real_records_;}
 void service_speaker_reset_();void drain_tx_completion_events_();void report_lost_speaker_frames_();
};
"""

MAIN = r"""
int main(){
 ESPAudioStack s;
 for(int i=0;i<4;++i)s.write(768);
 s.events={1,2};s.drain_tx_completion_events_();assert(s.reported==1536);
 s.report_lost_speaker_frames_();assert(s.reported==3072);
 s.report_lost_speaker_frames_();assert(s.reported==3072);
 ESPAudioStack done;done.write(768);done.events={1};done.drain_tx_completion_events_();
 done.report_lost_speaker_frames_();assert(done.reported==768);
 ESPAudioStack ring;ring.speaker_buffer_->bytes=4800;
 ring.service_speaker_reset_();assert(ring.reported==0);
 ring.request_speaker_reset_=true;ring.service_speaker_reset_();
 assert(ring.reported==2400 && ring.speaker_buffer_->bytes==0);
}
"""


def test_discarded_speaker_frames_are_reported_once(tmp_path):
    compiler = shutil.which("g++")
    if compiler is None:
        pytest.skip("g++ is not available")
    source = SOURCE.read_text(encoding="utf-8")
    bodies = []
    for name in FUNCTIONS:
        match = re.search(rf"^void ESPAudioStack::{name}\(\) \{{\n.*?^\}}\n", source, re.M | re.S)
        assert match is not None, name
        bodies.append(match.group(0))
    cpp = tmp_path / "accounting.cpp"
    cpp.write_text(PRELUDE + "".join(bodies) + MAIN, encoding="utf-8")
    binary = tmp_path / "accounting"
    subprocess.run([compiler, "-std=c++20", str(cpp), "-o", str(binary)], check=True)
    subprocess.run([str(binary)], check=True)
