"""Keep ordinary clock readings separate from monotonically increasing versions."""

from datetime import datetime
from unittest.mock import patch

import pytest

from backend.timestamps import next_version, utc_now


def test_ordinary_timestamps_follow_the_clock_without_advancing_versions():
    """Event time may repeat or move backwards; it is not a version generator."""
    with patch('backend.timestamps.datetime', wraps=datetime) as clock:
        clock.now.return_value = datetime.fromisoformat('2020-01-02T03:04:05.123456Z')
        assert utc_now() == '2020-01-02T03:04:05.123Z'
        assert utc_now() == '2020-01-02T03:04:05.123Z'
        assert next_version('2020-01-02T03:04:05.123456') == '2020-01-02T03:04:05.124Z'
        # Advancing one record must not alter the clock or another event.
        assert utc_now() == '2020-01-02T03:04:05.123Z'
        clock.now.return_value = datetime.fromisoformat('2019-12-31T00:00:00.987654Z')
        assert utc_now() == '2019-12-31T00:00:00.987Z'


@pytest.mark.parametrize('previous', ['', 'not-a-timestamp', '2020-02-30T00:00:00Z'])
def test_invalid_historical_versions_are_not_silently_repaired(previous):
    with pytest.raises(ValueError):
        next_version(previous)


def test_unrepresentable_next_millisecond_is_rejected():
    """Do not return a duplicate or rounded-down version at datetime's limit."""
    with patch('backend.timestamps.datetime', wraps=datetime) as clock:
        clock.now.return_value = datetime.fromisoformat('2020-01-02T03:04:05Z')
        with pytest.raises(OverflowError):
            next_version('9999-12-31T23:59:59.999999Z')
