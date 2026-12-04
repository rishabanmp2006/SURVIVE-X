import subprocess
import tempfile
import unittest
from pathlib import Path

from app import DisplayAdapter
from wokwi.display_adapter import TFTDisplay, display_text, region_delta


class RenderTests(unittest.TestCase):
    def test_append_restores_only_changed_glyph_cells(self):
        layers = [['r',0,0,320,240,0,None],['r',8,20,200,32,123,7]]
        old = layers + [['t',10,26,1,10,'ab|']]
        new = layers + [['t',10,26,1,10,'abc|']]
        self.assertEqual(region_delta(old,new),
                         [['r',22,26,12,8,123,None],['t',22,26,1,10,'c|']])
        self.assertEqual(region_delta(new,old),
                         [['r',22,26,12,8,123,None],['t',22,26,1,10,'|']])

    def test_local_feedback_repaired_on_unchanged_view(self):
        frame = [['r',0,0,320,240,2,None],['t',10,20,1,33,'Home']]
        repair = region_delta(frame,frame,[(15,18,24,27)])
        self.assertEqual(repair,[['r',10,18,24,10,2,None],frame[1]])
        self.assertEqual(region_delta(frame,frame),[])

    def test_wrap_preserves_classic_font_layout(self):
        display = TFTDisplay(handheld=True)
        for text in ('x'*120,'short   line\n\nnext','**safe** – café','a long line with several words'):
            clean = '\n'.join(display_text(line) for line in text.split('\n'))
            for width in (4,55,292):
                for size in ('med','large'):
                    self.assertEqual(display.wrap_text(text,width,size),
                                     DisplayAdapter.wrap_text(display,clean,width,size))

    def test_dial_steps_converge_without_overshoot(self):
        code = r'''#include "dial_motion.h"
#include <cassert>
int main() {
  for (float target : {1.f,359.f,180.f,0.2f}) {
    float current = 0;
    for (int i=0; i<100; ++i) {
      float next = dialStep(target,current,32);
      assert(fabsf(dialDifference(target,next)) <= fabsf(dialDifference(target,current))+0.0001f);
      current = next;
    }
    assert(fabsf(dialDifference(target,current)) < 0.001f);
  }
}'''
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory)/'step'
            subprocess.run(['c++','-std=c++17','-include','initializer_list','-Iunoq_sketch',
                            '-x','c++','-','-o',path],input=code,text=True,check=True)
            subprocess.run([path],check=True)

    def test_bulk_spi_wire_order_stride_and_call_count(self):
        code = r'''#include "tft_transfer.h"
#include <cassert>
#include <cstring>
struct Bus {
  unsigned calls = 0, bytes = 0;
  uint8_t red = 0xf8;
  void transfer(uint8_t *wire, unsigned count) {
    for (unsigned i = 0; i < count; i += 2) {
      assert(wire[i] == red && wire[i+1] == 0x1f);
    }
    memset(wire, 0, count); // The real Zephyr transceiver overwrites TX memory.
    ++calls; bytes += count;
  }
};
int main() {
  Bus bus;
  uint8_t wire[640];
  uint16_t band[320*16];
  for (auto &pixel : band) pixel = 0xf81f;
  for (int i=0;i<15;++i) transferPixelRows(bus,band,320,320,16,wire);
  assert(bus.calls == 240 && bus.bytes == 153600);
  for (int i=0;i<16;++i) band[i*320] = 0;
  transferPixelRows(bus,band+1,320,69,16,wire);
  assert(bus.calls == 256 && bus.bytes == 153600+69*16*2);
}'''
        with tempfile.TemporaryDirectory() as directory:
            exe = Path(directory)/'spi'
            subprocess.run(['c++','-std=c++17','-Iunoq_sketch','-x','c++','-','-o',exe],
                           input=code,text=True,check=True)
            subprocess.run([exe],check=True)

    def test_busy_encoder_retries_latest_state_with_contiguous_records(self):
        import json
        from unittest.mock import patch
        from app import Screen
        from unoq_bridge import BridgeLink

        class View:
            current_screen = Screen.HOME
            label = 'old'

            def render(self, display):
                display.clear()
                display.draw_text(4,4,self.label)

        with patch.object(BridgeLink,'_worker'):
            link = BridgeLink()
        self.addCleanup(link.close)
        link._new_session()
        link.sending = False
        link.confirmed = True
        view = View()
        with patch.object(link,'_send',return_value=False):
            seq = link.encoder.seq
            link.update(view,True)
            self.assertTrue(link.dirty)
            self.assertIsNone(link.encoder.pending)
            self.assertEqual(seq,link.encoder.seq)
        view.label = 'newest'
        with patch.object(link,'_send',return_value=True) as send:
            link.update(view)
        records = [json.loads(line) for line in send.call_args.args[0]]
        self.assertEqual(records[0]['seq'],seq+1)
        self.assertEqual(records[0]['body']['mode'],'FULL')
        self.assertEqual(link.encoder.pending[2][-1][-1],'newest')
