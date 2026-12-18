import unittest
from research_h1_donchian import CONFIGS, _donchian, _find_entry, _exit

class DonchianResearchTests(unittest.TestCase):
    def test_grid_is_predeclared_and_bounded(self):
        self.assertEqual(len(CONFIGS),16)
        self.assertEqual({x["direction"] for x in CONFIGS},{"LONG","SHORT"})
        self.assertEqual({x["channel"] for x in CONFIGS},{20,40})
        self.assertEqual({x["adx_min"] for x in CONFIGS},{18.0,22.0})
        self.assertEqual({x["stop_atr"] for x in CONFIGS},{2.0,2.5})
        self.assertTrue(all(x["take_r"]==3.0 for x in CONFIGS))

    def test_donchian_excludes_current_signal_candle(self):
        rows=[{"h":float(i+1),"l":float(i)} for i in range(25)]
        upper,lower=_donchian(rows,20,20)
        self.assertEqual(upper,20.0)
        self.assertEqual(lower,0.0)

    def test_donchian_requires_full_lookback(self):
        self.assertEqual(_donchian([{"h":2,"l":1}],1,20),(None,None))

    def test_entry_does_not_chase_gap(self):
        candles=[{"o":102,"h":104,"l":101}]
        self.assertIsNone(_find_entry(candles,0,100,"LONG"))
        candles=[{"o":98,"h":99,"l":97}]
        self.assertIsNone(_find_entry(candles,0,100,"SHORT"))

    def test_stop_first_on_ambiguous_long_bar(self):
        result=_exit({"o":100,"h":140,"l":70}, "LONG",90,130,10)
        self.assertEqual(result[0],"LOSS")

    def test_stop_first_on_ambiguous_short_bar(self):
        result=_exit({"o":100,"h":130,"l":60}, "SHORT",110,70,10)
        self.assertEqual(result[0],"LOSS")

if __name__=="__main__": unittest.main()
