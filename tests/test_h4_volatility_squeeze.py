import unittest
from research_h4_volatility_squeeze import p20,bbw,aggregate
class TestSqueeze(unittest.TestCase):
 def test_percentile20(self): self.assertEqual(p20(list(range(100))),19)
 def test_bollinger_width_warmup(self):
  z=bbw([float(x) for x in range(1,25)])
  self.assertTrue(all(x is None for x in z[:19]));self.assertIsNotNone(z[19])
 def test_only_complete_h4(self):
  r=[{"t":i*900000,"o":1,"h":2,"l":.5,"c":1.5,"v":3} for i in range(16)]
  self.assertEqual(len(aggregate(r)),1);self.assertEqual(len(aggregate(r[:-1])),0)
if __name__=="__main__":unittest.main()
