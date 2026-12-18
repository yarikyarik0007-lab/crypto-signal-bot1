import unittest
from research_h4_spike_fade import aggregate_closed_4h, _signal, CONFIGS

class SpikeFadeTests(unittest.TestCase):
 def test_grid_size_and_frozen_target_range(self):
  self.assertEqual(len(CONFIGS),8)
  self.assertEqual({x["take_r"] for x in CONFIGS},{1.5,2.0})
 def test_only_complete_aligned_h4_bars(self):
  rows=[]
  for t in (14400000,18000000,21600000,25200000,28800000):
   rows.append({"t":t,"o":10,"h":12,"l":9,"c":11,"v":1})
  out=aggregate_closed_4h(rows)
  self.assertEqual(len(out),1)
  self.assertEqual(out[0]["t"],14400000)
  self.assertEqual(out[0]["v"],4)
 def test_spike_requires_all_conditions(self):
  cfg=CONFIGS[0]
  candles=[{"t":i*14400000,"o":100,"h":101,"l":99,"c":100,"v":10} for i in range(25)]
  candles[-1]={"t":24*14400000,"o":106,"h":112,"l":105,"c":108,"v":30}
  atr=[2.0]*25; rsi=[70.0]*25
  self.assertIsNotNone(_signal(candles,atr,rsi,24,cfg))
  candles[-1]["v"]=10
  self.assertIsNone(_signal(candles,atr,rsi,24,cfg))
 def test_no_signal_without_lookback(self):
  self.assertIsNone(_signal([],[],[],0,CONFIGS[0]))
if __name__=="__main__": unittest.main()
