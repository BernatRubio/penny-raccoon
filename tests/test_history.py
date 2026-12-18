from datetime import datetime, timedelta
from decimal import Decimal as D

from app.history import (
    Best,
    Offer,
    best_of,
    best_series,
    daily_best,
    daily_lows,
    last_move,
    spark,
    verdict,
)

T0 = datetime(2026, 12, 1)


def t(day):
    return T0 + timedelta(days=day)


def test_best_of_prefers_cheapest_buyable_shop():
    assert best_of(
        [Offer(D(30), True), Offer(D(25), False), Offer(D(28), None)]
    ) == Best(D(28), True)  # 25 is out of stock
    # nobody sells it
    assert best_of([Offer(D(25), False), Offer(None, False)]) == Best(None, False)
    assert best_of([Offer(None, None)]) == Best(None, None)  # nothing known yet
    assert best_of([]) == Best(None, None)


def test_series_merges_shops_and_only_steps_when_the_best_changes():
    histories = {
        1: [(t(0), D(100), True), (t(5), D(90), True)],  # amazon
        # pccomponentes
        2: [(t(2), D(95), True), (t(3), D(120), True), (t(6), D(85), False)],
    }
    series = best_series(histories)
    assert [(at.day, b.price) for at, b in series] == [
        (1, D(100)),
        (3, D(95)),
        (4, D(100)),
        (6, D(90)),
    ]
    # day 7: shop 2 drops to 85 but is out of stock, so the best stays 90: no new step
    move = last_move(series)
    assert (move.kind, move.old, move.new, round(move.pct)) == (
        "drop",
        D(100),
        D(90),
        10,
    )


def test_simultaneous_changes_are_one_step():
    series = best_series({1: [(t(0), D(50), True)], 2: [(t(0), D(30), True)]})
    # not 50 then 30: that "drop" never happened
    assert [(b.price) for _, b in series] == [D(30)]
    assert last_move(series) is None


def test_moves_for_stock_changes():
    gone = best_series({1: [(t(0), D(50), True), (t(1), D(50), False)]})
    assert last_move(gone).kind == "gone"
    back = best_series({1: [(t(0), D(50), False), (t(1), D(50), True)]})
    assert last_move(back).kind == "back"
    # one shop sells out but another still has it: the best just moves to the other shop's price
    other = best_series(
        {1: [(t(0), D(50), True), (t(2), D(50), False)], 2: [(t(1), D(60), True)]}
    )
    assert (last_move(other).kind, last_move(other).new) == ("rise", D(60))
    assert last_move(best_series({1: [(t(0), D(50), True)]})) is None


def test_daily_lows_take_each_days_cheapest_buyable_price():
    from datetime import date
    from zoneinfo import ZoneInfo

    madrid = ZoneInfo("Europe/Madrid")
    days = [date(2026, 12, d) for d in (1, 2, 3, 4, 5)]
    points = [
        # 23:30 in Madrid: still the 1st there
        (datetime(2026, 12, 1, 22, 30), D(50), True),
        # drops in the morning of the 2nd...
        (datetime(2026, 12, 2, 9, 0), D(45), True),
        # ...and rises again: the 2nd's low is 45
        (datetime(2026, 12, 2, 18, 0), D(48), True),
        # 23:30 on the 3rd in Madrid: out of stock all of the 4th
        (datetime(2026, 12, 3, 22, 30), D(40), False),
        (datetime(2026, 12, 5, 12, 0), D(41), True),  # back on the 5th
    ]
    assert daily_lows(points, days, madrid) == [D(50), D(45), D(48), None, D(41)]
    # before tracking started
    assert daily_lows(points, [date(2026, 11, 30)], madrid) == [None]


def test_daily_best_is_the_cheapest_shop_each_day():
    assert daily_best([[D(5), None, D(9)], [D(6), D(7), None]]) == [D(5), D(7), D(9)]
    assert daily_best([[None, None]]) == [None, None]


def test_verdict_compares_today_with_the_days_tracked():
    month = [D(50)] * 10 + [D(40)] * 10 + [D(45)] * 10
    v = verdict(D(42), month)
    assert (v.level, v.cheaper_than_pct, v.low, v.high, v.avg, v.days) == (
        "good",
        67,
        D(40),
        D(50),
        D(45),
        30,
    )
    assert verdict(D(40), month).level == "record"
    # cheaper than ever: the range bar still has it in
    assert verdict(D(38), month).low == D(38)
    assert verdict(D(46), month).level == "usual"  # 10 of 30 days were dearer: 33 %
    assert verdict(D(50), month).level == "high"
    assert verdict(D(46), month).pos(D(46)) == 60
    # its usual price, after a short sale and a short rise: usual, though few days were dearer
    usual = verdict(D(45), [D(50)] * 2 + [D(40)] * 1 + [D(45)] * 12)
    assert (usual.level, usual.cheaper_than_pct) == ("usual", 13)
    # back at its list price after a 3-day sale: the highest price, but not a high one
    assert verdict(D(99), [D(99)] * 27 + [D(79)] * 3).level == "usual"


def test_no_verdict_without_enough_history_or_a_price():
    soon = verdict(D(40), [D(50)] * 5 + [D(40)] * 5)
    assert (soon.level, soon.new) == (None, True)  # 10 days: too soon
    flat = verdict(D(40), [D(40)] * 30)
    assert (flat.level, flat.low, flat.high, flat.pos(D(40))) == (None, D(40), D(40), 0)
    # rose this morning: today's daily low is still 40
    risen = verdict(D(45), [D(40)] * 30)
    assert (risen.level, risen.cheaper_than_pct, risen.high) == ("high", 0, D(45))
    assert verdict(None, [D(40)] * 30) is None  # out of stock everywhere
    assert verdict(D(40), [None, None]) is None
    assert verdict(D(40), [D(99)] * 400 + [D(40)] * 20).days == 365  # a year at most


def test_spark_draws_steps_and_breaks_at_gaps():
    assert spark([D(10), D(20), None, D(10)], w=4, h=10) == [
        "0.0,9.0 1.0,9.0 1.0,1.0 2.0,1.0",
        "3.0,9.0 4.0,9.0",
    ]
    assert spark([D(5), D(5)], w=2, h=10) == ["0.0,5.0 1.0,5.0 1.0,5.0 2.0,5.0"]
    assert spark([None]) == []
