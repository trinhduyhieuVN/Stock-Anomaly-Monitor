"""Test verifying that check_legacy_untouched script passes."""
from scripts.live.check_legacy_untouched import check_legacy_untouched


def test_legacy_files_are_untouched():
    assert check_legacy_untouched() == 0
