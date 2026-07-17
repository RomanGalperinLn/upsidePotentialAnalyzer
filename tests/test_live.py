"""One live end-to-end test (§14). Skipped by default; run manually: pytest -m live"""
import pytest


@pytest.mark.live
def test_live_end_to_end_voo():
    from spyglass.cache import Cache
    from spyglass.fetch.targets.base import build_chain
    from spyglass.service import DataService

    service = DataService(Cache(enabled=False), build_chain())
    rep = service.run_fund("VOO", top_n=5, min_analysts=1)
    assert rep.fund_type == "ETF"
    assert rep.total_count == 5
    assert rep.covered_count >= 3            # mega-caps: coverage should exist
    assert rep.weighted_upside_covered is not None
    assert rep.covered_weight <= rep.top10_weight <= 1.0
