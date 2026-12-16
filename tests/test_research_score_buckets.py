from research_v11 import summarize_score_buckets


def test_score_bucket_summary_uses_signal_score():
    trades = [
        {"score": 74, "r": 1.8, "entry_time": 1, "exit_reason": "TAKE_PROFIT"},
        {"score": 82, "r": -1.1, "entry_time": 2, "exit_reason": "STOP_LOSS"},
        {"score": 68, "r": 0.4, "entry_time": 3, "exit_reason": "TIME_EXIT"},
        {"score": 74, "r": -1.0, "entry_time": 4, "exit_reason": "STOP_LOSS"},
    ]
    result = summarize_score_buckets(trades)
    assert result["70-79"]["trades"] == 2
    assert result["70-79"]["total_r"] == 0.8
    assert result["80-89"]["trades"] == 1
    assert result["60-69"]["trades"] == 1
    assert result["90-100"]["trades"] == 0


def test_score_bucket_summary_does_not_assign_missing_score():
    result = summarize_score_buckets([{"r": 1.0, "entry_time": 1}])
    assert sum(bucket["trades"] for bucket in result.values()) == 0
