"""The AEC reference must be exactly what was played, short reads included."""

from pathlib import Path
import re
import shutil
import subprocess

import pytest

COMPONENT = Path(__file__).resolve().parents[1] / "esphome/components/esp_audio_stack"
SOURCE = COMPONENT / "audio_pipeline.cpp"

PRELUDE = r"""
#undef NDEBUG
#include <algorithm>
#include <atomic>
#include <cassert>
#include <climits>
#include <cstddef>
#include <cstdint>
#include <cstring>
#include <deque>
#include <memory>
#include <vector>
#define USE_AUDIO_PROCESSOR
#define USE_ESP_AUDIO_STACK_MONO_REF
#define ESP_LOGE(...)
namespace esp_audio_libs::gain{void apply(const uint8_t*,uint8_t*,int32_t,size_t,size_t){}}
struct SpeakerRing{std::deque<size_t> reads;size_t available(){return 1000;}
 size_t read(void*d,size_t n,int){size_t got=reads.front();reads.pop_front();assert(got<=n);
  auto*p=static_cast<int16_t*>(d);for(size_t i=0;i<got/2;i++)p[i]=1000+i;return got;}};
struct RefRing{std::deque<std::vector<int16_t>> frames;size_t n=0;
 size_t available(){return frames.size()*n;}
 void write(void*d,size_t b){n=b;auto*p=static_cast<int16_t*>(d);frames.emplace_back(p,p+b/2);}
 void read(void*d,size_t b,int){memcpy(d,frames.front().data(),b);frames.pop_front();}};
struct Converter{bool process(const int16_t*in,int16_t*out,size_t n){memcpy(out,in,n*2);return true;}};
struct AudioTaskCtx{bool speaker_running=true,speaker_paused=false,speaker_underrun=false,speaker_primed=false,
 processor_enabled=true,mic_running=true,use_tdm_bus=false;
 size_t speaker_got=0,speaker_frame_bytes=16,bus_frame_size=8,input_frame_bytes=16;
 size_t num_ch=1,i2s_bps=2,tdm_tx_frame_bytes=16;
 uint8_t speaker_hold_frames=0;int speaker_channels=1;int32_t hot_output_volume_q31=INT32_MAX;
 int16_t spk[8]{},ref[8]{},clock[8]{};int16_t*spk_buffer=spk,*spk_ref_buffer=ref;void*tx_clock_buffer=clock;};
struct ESPAudioStack{void*tx_handle_=this;uint32_t speaker_frames_unreported_=0;size_t speaker_buffer_size_=64;
 std::unique_ptr<SpeakerRing> speaker_buffer_=std::make_unique<SpeakerRing>();
 std::unique_ptr<RefRing> aec_ref_ring_buffer_;
 int16_t direct[8]{};int16_t*direct_aec_ref_=direct;bool direct_aec_ref_valid_=false;
 Converter play_ref_rate_converter_;std::atomic<bool> has_i2s_error_{false},audio_stack_running_{true};
 std::vector<int16_t> played;
 bool format_tx_frame_(AudioTaskCtx&c,void**d,size_t*b){*d=c.spk_buffer;*b=c.speaker_frame_bytes;return true;}
 bool write_tx_dma_blocks_(AudioTaskCtx&,void*d,size_t b,size_t){
  auto*p=static_cast<int16_t*>(d);played.assign(p,p+b/2);return true;}
 bool speaker_may_start_(AudioTaskCtx&);void process_tx_path_(AudioTaskCtx&);void process_tx_clock_only_(AudioTaskCtx&);
 void fill_mono_aec_reference_(AudioTaskCtx&);};
"""

MAIN = r"""
int main(){
 ESPAudioStack s;AudioTaskCtx c;
#ifdef USE_ESP_AUDIO_STACK_RING_REF
 s.aec_ref_ring_buffer_=std::make_unique<RefRing>();
#endif
 // full, short, empty, full, one sample, full: each reference equals the frame played before it.
 for(size_t got:{16,6,0,16,2,16}){
  s.speaker_buffer_->reads.push_back(got);
  s.process_tx_path_(c);
  s.fill_mono_aec_reference_(c);
  assert(!memcmp(c.ref,s.played.data(),16));
 }
 // Playback stops: the clock-only silence that follows has a silent reference.
 s.process_tx_clock_only_(c);
 s.fill_mono_aec_reference_(c);
 for(int16_t v:c.ref)assert(v==0);
}
"""


def function(text: str, name: str) -> str:
    match = re.search(rf"^\S+ ESPAudioStack::{name}\(.*?^}}$", text, re.M | re.S)
    assert match, name
    return match.group(0)


def run(tmp_path, program: str, *flags: str) -> None:
    compiler = shutil.which("g++") or shutil.which("clang++")
    if compiler is None:
        pytest.skip("no C++ compiler")
    source = tmp_path / "test.cpp"
    source.write_text(program)
    binary = tmp_path / "test"
    subprocess.run([compiler, "-std=c++20", "-Wall", *flags, str(source), "-o", str(binary)], check=True)
    subprocess.run([str(binary)], check=True)


@pytest.mark.parametrize("mode", ["RING_REF", "PREVIOUS_FRAME_REF"])
def test_reference_matches_played_frames(tmp_path, mode):
    text = SOURCE.read_text()
    names = ("speaker_may_start_", "process_tx_path_", "process_tx_clock_only_", "fill_mono_aec_reference_")
    body = "\n".join(function(text, name) for name in names)
    run(tmp_path, PRELUDE + body + MAIN, f"-DUSE_ESP_AUDIO_STACK_{mode}")


PROBE_MAIN = r"""
#undef NDEBUG
#include <cassert>
#include <cmath>
#include <vector>
#include "echo_probe.h"
using esphome::esp_audio_stack::EchoProbe;
int main(){
 for(int n:{256,512,942,960,1024})for(int lag:{-1600,-300,0,480,1500,3200})for(int sign:{1,-1}){
  EchoProbe p;std::vector<int16_t> history(2*EchoProbe::HISTORY);p.set_history(history.data());
  const int start=40*n+100,total=120*n;
  std::vector<int16_t> mic(total*2),ref(total),out(total);
  // Loud unrelated sound after the search window must not leak into it.
  for(int i=start+8*1024;i<total;i++)mic[2*i]=((i*7919)%8001)-4000;
  // 100 ms chirp, 500 Hz to 4 kHz.
  for(int i=0;i<1600;i++){const double t=i/16000.0;
   const double v=std::sin(2*M_PI*(500*t+17500*t*t));
   ref[start+i]=8000*v;mic[2*(start+lag+i)]=sign*4000*v;out[start+lag+i]=400*v;}
  for(int i=0;i<total;i++){mic[2*i]+=(i*7919)%41-20;mic[2*i+1]=32000;}
  int results=0,got=0;float match=0;
  for(int f=0;f<120;f++){
   p.add_frame(&mic[f*n*2],2,&ref[f*n],n,&out[f*n],n);
   if(p.search_lag(700,&got,&match))results++;
  }
  assert(results==1);assert(got==lag);assert(match>0.95f&&match<1.01f);
  assert(p.mic_peak>=3990&&p.mic_peak<4040);
  if(lag==0&&n==512){const float cut=p.mic_play.dbfs()-p.out_play.dbfs();assert(cut>19.5f&&cut<20.5f);}
  p.reset_interval();assert(p.ref_play.samples==0&&p.ref_play.dbfs()==-120.0f);
 }
 // Without storage the levels still work and no capture starts.
 EchoProbe bare;std::vector<int16_t> loud(512,9000);int l;float m;
 for(int f=0;f<40;f++)bare.add_frame(loud.data(),1,loud.data(),512,loud.data(),512);
 assert(!bare.search_lag(9999,&l,&m)&&bare.mic_play.dbfs()>-12.0f);
}
"""


def test_echo_probe_levels_and_lag(tmp_path):
    run(tmp_path, PROBE_MAIN, f"-I{COMPONENT}")
