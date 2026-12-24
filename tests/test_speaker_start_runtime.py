"""Sound that arrives in pieces smaller than a frame must play without a gap."""

from pathlib import Path
import re
import shutil
import subprocess

import pytest

SOURCE = Path(__file__).resolve().parents[1] / "esphome/components/esp_audio_stack/audio_pipeline.cpp"

PRELUDE = r"""
#undef NDEBUG
#include <algorithm>
#include <cassert>
#include <cstddef>
#include <cstdint>
#include <memory>
struct Ring{size_t bytes=0;size_t available(){return bytes;}
 size_t read(size_t n){n=std::min(n,bytes);bytes-=n;return n;}};
struct AudioTaskCtx{size_t speaker_frame_bytes=6144;bool speaker_primed=false;uint8_t speaker_hold_frames=0;};
struct ESPAudioStack{std::unique_ptr<Ring> speaker_buffer_=std::make_unique<Ring>();
 size_t speaker_buffer_size_=24000;bool speaker_may_start_(AudioTaskCtx&);
 // The read step of process_tx_path_.
 size_t frame(AudioTaskCtx&c){size_t got=speaker_may_start_(c)?speaker_buffer_->read(c.speaker_frame_bytes):0;
  if(got<c.speaker_frame_bytes)c.speaker_primed=false;return got;}};
"""

MAIN = r"""
// Plays `total` bytes delivered `piece` at a time; returns the number of frames
// that ended in padding although more sound followed.
int gaps(size_t total,size_t piece,int pieces_per_frame,int *frames){
 ESPAudioStack s;AudioTaskCtx c;size_t sent=0,played=0;int result=0;*frames=0;
 while(played<total){
  for(int i=0;i<pieces_per_frame&&sent<total;i++){
   const size_t n=std::min({piece,total-sent,s.speaker_buffer_size_-s.speaker_buffer_->bytes});
   s.speaker_buffer_->bytes+=n;sent+=n;}
  const bool started=played>0;const size_t got=s.frame(c);played+=got;
  if(got<c.speaker_frame_bytes&&played<total&&(started||got>0))result++;
  assert(++*frames<1000);
 }
 return result;
}
int main(){
 int frames;
 assert(gaps(120000,4800,2,&frames)==0);           // 50 ms pieces, faster than real time
 assert(gaps(120000,24000,1,&frames)==0);          // already queued
 for(size_t tiny:{2,960,6144,6146,12286}){         // shorter than the wait: still played, soon
  assert(gaps(tiny,4800,3,&frames)==0);assert(frames<=6);}
 // One stall in the middle gives one gap, not a string of chopped frames.
 ESPAudioStack s;AudioTaskCtx c;s.speaker_buffer_->bytes=12288+1000;int padded=0;
 while(s.frame(c)==6144){}
 for(int i=0;i<4;i++){s.speaker_buffer_->bytes+=4800;const size_t got=s.frame(c);if(got>0&&got<6144)padded++;}
 assert(padded<=1);
}
"""


def test_start_waits_for_two_frames(tmp_path):
    compiler = shutil.which("g++") or shutil.which("clang++")
    if compiler is None:
        pytest.skip("no C++ compiler")
    text = SOURCE.read_text()
    body = re.search(r"^bool ESPAudioStack::speaker_may_start_\(.*?^}$", text, re.M | re.S)
    assert body
    source = tmp_path / "test.cpp"
    source.write_text(PRELUDE + body.group(0) + MAIN)
    subprocess.run([compiler, "-std=c++20", "-Wall", str(source), "-o", str(tmp_path / "test")], check=True)
    subprocess.run([str(tmp_path / "test")], check=True)
    # The harness mirrors this step of the real function.
    assert re.search(r"speaker_may_start_\(ctx\)\s*\? this->speaker_buffer_->read\(", text)
    assert "if (got < ctx.speaker_frame_bytes) {\n      ctx.speaker_primed = false;" in text
