import unittest
from research_derivatives_event_study import ARCHIVE_PROVENANCE, align_timestamped_oi, assign_chronological_split, bootstrap_mean_ci, build_events, has_contiguous_context, parse_metrics_rows
M15=900_000

class DerivativesEventStudyTests(unittest.TestCase):
    def test_archive_provenance_does_not_claim_strict_point_in_time(self):
        self.assertFalse(ARCHIVE_PROVENANCE["archive_publication_timestamp_available"])
        self.assertFalse(ARCHIVE_PROVENANCE["historical_availability_verified"])
        self.assertFalse(ARCHIVE_PROVENANCE["strict_point_in_time_claim_supported"])

    def test_metrics_parser_skips_header_and_bad_rows(self):
        rows=[["create_time","symbol","sum_open_interest","sum_open_interest_value"],
              ["1700000000000","BTCUSDT","100","5000000"],
              ["bad","BTCUSDT","100","5000000"],["1700000300000","BTCUSDT","0","0"]]
        parsed=parse_metrics_rows(rows,1_699_999_000_000,1_700_001_000_000)
        self.assertEqual(len(parsed),1); self.assertEqual(parsed[0]["oi_value"],5_000_000)
    def test_future_oi_is_never_used(self):
        candles=[{"t":0,"o":10,"h":11,"l":9,"c":10,"v":1}]
        metrics=[{"t":M15+1,"oi":100,"oi_value":1000}]
        self.assertEqual(align_timestamped_oi(candles,metrics,[]),[])
    def test_stale_oi_is_dropped(self):
        candles=[{"t":2*M15,"o":10,"h":11,"l":9,"c":10,"v":1}]
        self.assertEqual(align_timestamped_oi(candles,[{"t":0,"oi":100,"oi_value":1000}],[]),[])
    def test_recent_oi_is_aligned_at_close(self):
        candles=[{"t":0,"o":10,"h":11,"l":9,"c":10,"v":1}]
        aligned=align_timestamped_oi(candles,[{"t":600_000,"oi":100,"oi_value":1000}],[])
        self.assertEqual(len(aligned),1); self.assertEqual(aligned[0]["oi_age_ms"],300_000)
    def test_bootstrap_is_deterministic(self):
        self.assertEqual(bootstrap_mean_ci([1.,2.,3.],100,7),bootstrap_mean_ci([1.,2.,3.],100,7))
    def test_event_windows_reject_missing_oi_bars(self):
        rows=[{"t":i*M15} for i in range(110)]
        self.assertTrue(has_contiguous_context(rows,55,48,48))
        rows[60]["t"] += M15
        self.assertFalse(has_contiguous_context(rows,55,48,48))
    def test_missing_funding_does_not_break_other_event_families(self):
        rows=[{"t":i*M15,"o":100,"h":101,"l":99,"c":100,"v":100,
               "oi":1000,"oi_value":1_000_000,"oi_age_ms":1000,
               "funding_rate":None,"funding_age_ms":None} for i in range(110)]
        self.assertEqual(build_events(rows,"BTC"),[])
    def test_split_drops_event_whose_forward_horizon_crosses_boundary(self):
        rows=[{"t":i*M15} for i in range(120)]
        event={"index":55}
        self.assertEqual(assign_chronological_split(event,rows,60*M15,90*M15,119*M15),None)
        event={"index":5}
        self.assertEqual(assign_chronological_split(event,rows,60*M15,90*M15,119*M15),"train")
    def test_event_engine_needs_history(self):
        rows=[{"t":i*M15,"o":100,"h":101,"l":99,"c":100,"v":100,"oi":1000,
               "oi_value":1_000_000,"oi_age_ms":1000,"funding_rate":.0001,"funding_age_ms":0} for i in range(50)]
        self.assertEqual(build_events(rows,"BTC"),[])

if __name__=="__main__": unittest.main()
