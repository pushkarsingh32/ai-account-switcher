from datetime import datetime, timezone

from claude_switcher.warmup import window_idle

NOW = datetime(2026, 12, 23, 10, 0, tzinfo=timezone.utc)


def test_no_reset_time_means_idle():
    assert window_idle({"five_hour": {"utilization": 0.0, "resets_at": None}}, NOW)


def test_reset_in_past_means_idle():
    assert window_idle({"five_hour": {"utilization": 40, "resets_at": "2026-12-23T09:00:00+00:00"}}, NOW)


def test_running_window_is_not_idle():
    assert not window_idle({"five_hour": {"utilization": 40, "resets_at": "2026-12-23T12:00:00Z"}}, NOW)


def test_errors_and_missing_data_never_trigger_hello():
    assert not window_idle(None, NOW)
    assert not window_idle({"error": {"code": "login_required"}}, NOW)
    assert not window_idle({}, NOW)


def test_null_five_hour_block_in_valid_response_means_idle():
    assert window_idle({"five_hour": None, "seven_day": {"utilization": 5}}, NOW)
