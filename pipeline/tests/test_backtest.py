from datetime import date

import pytest

from surge import backtest


def test_reliability_bins_and_rates():
    rows = [{"p": 0.3, "y": True}, {"p": 0.3, "y": False}, {"p": 0.25, "y": False}, {"p": 0.97, "y": True}]
    rel = {r["bin"]: r for r in backtest.reliability(rows)}
    assert rel["20%–40%"]["n"] == 3
    assert rel["20%–40%"]["observed"] == pytest.approx(1 / 3, abs=1e-4)
    assert rel["95%–99%"]["forecast"] == pytest.approx(0.97)


def test_skill_against_baseline():
    rows = [{"p": 0.9, "base": 0.5, "y": True}, {"p": 0.1, "base": 0.5, "y": False}]
    s = backtest.skill(rows)
    assert s["brier"] == pytest.approx(0.01) and s["brier_baseline"] == pytest.approx(0.25)
    assert s["skill_vs_baseline"] == pytest.approx(0.96)


def test_band_coverage():
    rows = [{"y": y, "p10": 0.7, "p50": 0.75, "p90": 0.8} for y in (0.65, 0.72, 0.75, 0.79, 0.85)]
    c = backtest.band_coverage(rows)
    assert (c["inside_80"], c["below_p10"], c["above_p90"]) == (0.6, 0.2, 0.2)


def test_voluntary_gap_detected():
    assert backtest._in_gap(date(2024, 6, 1))
    assert not backtest._in_gap(date(2024, 12, 7))
