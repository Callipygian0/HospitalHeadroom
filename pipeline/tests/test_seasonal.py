from datetime import date, timedelta

from surge import seasonal


def test_anchors_2026():
    tg, xmas = seasonal.anchors(2026)
    assert tg == date(2026, 11, 28)  # Thanksgiving Thu 26 Nov -> week ending Sat 28
    assert xmas == date(2026, 12, 26)


def test_keys_follow_holiday_position():
    assert seasonal.key(date(2026, 11, 28)) == ("T", 0)
    assert seasonal.key(date(2026, 12, 26)) == ("X", 0)
    assert seasonal.key(date(2027, 1, 9)) == ("X", 2)
    assert seasonal.key(date(2026, 8, 1))[0] == "W"


def test_same_position_maps_christmas_week_across_years():
    assert seasonal.same_position(date(2026, 12, 26), 2023) == seasonal.anchors(2023)[1]
    assert seasonal.same_position(date(2026, 11, 28), 2024) == seasonal.anchors(2024)[0]


def _series(drop_by_season):
    """Flat 0.6 share with a drop in Christmas week, per season."""
    out = {}
    for season, drop in drop_by_season.items():
        xmas = seasonal.anchors(season)[1]
        for k in range(-3, 7):
            out[xmas + timedelta(days=7 * k)] = 0.6 - (drop if k == 0 else 0.0)
    return out


def test_shift_learns_christmas_dip_and_shrinks_to_national():
    nat = _series({2022: 0.06, 2023: 0.06, 2024: 0.06})
    state = _series({2022: 0.10, 2023: 0.10, 2024: 0.10})
    xmas26 = seasonal.anchors(2026)[1]
    t0 = xmas26 - timedelta(days=14)
    sh = seasonal.shift(state, nat, t0, xmas26)
    assert sh.years == 3
    # (3 * -0.10 + 2 * -0.06) / 5
    assert abs(sh.mean - (-0.084)) < 1e-9


def test_shift_ignores_covid_seasons_and_the_current_one():
    nat = _series({2020: 0.30, 2021: 0.30, 2022: 0.05, 2023: 0.05, 2026: 0.50})
    xmas26 = seasonal.anchors(2026)[1]
    sh = seasonal.shift(nat, nat, xmas26 - timedelta(days=14), xmas26)
    assert sh.years == 2 and abs(sh.mean + 0.05) < 1e-9


def test_too_few_years_means_no_shift():
    nat = _series({2024: 0.05})
    xmas26 = seasonal.anchors(2026)[1]
    assert seasonal.shift(nat, nat, xmas26 - timedelta(days=7), xmas26).mean == 0.0


def test_touches_holiday():
    tg, xmas = seasonal.anchors(2026)
    assert seasonal.touches_holiday(date(2026, 10, 3), tg)  # into Thanksgiving week
    assert seasonal.touches_holiday(xmas, date(2027, 2, 13))  # out of Christmas week
    assert not seasonal.touches_holiday(date(2026, 9, 5), date(2026, 10, 3))
