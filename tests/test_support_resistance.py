import unittest
from research_support_resistance import _pivot, _near_fib, _closest, VARIANTS

class SupportResistanceTests(unittest.TestCase):
    def test_four_predeclared_variants(self):
        self.assertEqual([x["name"] for x in VARIANTS],
          ["zones_only","zones_fib","zones_volume","zones_fib_volume"])
    def test_pivot_uses_both_sides(self):
        rows=[{"h":10,"l":8} for _ in range(7)]
        rows[3]={"h":15,"l":7}
        self.assertTrue(_pivot(rows,3,"support"))
        self.assertTrue(_pivot(rows,3,"resistance"))
        rows[4]={"h":16,"l":6}
        self.assertFalse(_pivot(rows,3,"support"))
    def test_fibonacci_nearness(self):
        swing={"fib":{0.5:100.0,0.618:95.0}}
        self.assertTrue(_near_fib(100.2,swing,1.0))
        self.assertFalse(_near_fib(110.0,swing,1.0))
    def test_closest_levels_are_directional(self):
        levels={"support":[{"price":90},{"price":95}],"resistance":[{"price":105},{"price":110}]}
        self.assertEqual(_closest(levels,100,"support")["price"],95)
        self.assertEqual(_closest(levels,100,"resistance")["price"],105)

if __name__=="__main__":unittest.main()
