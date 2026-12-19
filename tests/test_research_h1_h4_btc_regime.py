import unittest
import pandas as pd
from research_h1_h4_btc_regime import _aggregate, _closed_h4_map, HOUR_MS, FOUR_H_MS

class H1H4ResearchTests(unittest.TestCase):
    def test_aggregate_requires_complete_bars(self):
        rows=[{'t':i*900000,'o':1+i,'h':2+i,'l':i,'c':1.5+i,'v':10} for i in range(4)]
        self.assertEqual(len(_aggregate(rows,HOUR_MS)),1)
        self.assertEqual(len(_aggregate(rows[:-1],HOUR_MS)),0)

    def test_h4_mapping_never_uses_unclosed_bar(self):
        idx=pd.Index([i*HOUR_MS for i in range(8)],dtype='int64')
        h4=pd.DataFrame({'o':[1,2],'h':[2,3],'l':[0,1],'c':[1.5,2.5],'v':[1,1]},index=pd.Index([0,FOUR_H_MS],dtype='int64'))
        mapped=_closed_h4_map(idx,h4)
        self.assertTrue(pd.isna(mapped.loc[0,'c']))
        self.assertEqual(mapped.loc[3*HOUR_MS,'c'],1.5)
        self.assertEqual(mapped.loc[7*HOUR_MS,'c'],2.5)

if __name__=='__main__': unittest.main()
