from decimal import Decimal as D

import pytest

from app.alerts import Rules, reasons
from app.history import Best


@pytest.mark.parametrize(
    "old,new,lowest,rules,expected",
    [
        # target: fires on crossing, not while it stays below
        (
            Best(D(60), True),
            Best(D(45), True),
            D(50),
            Rules(target_price=D(50), notify_atl=False),
            ["target"],
        ),
        (
            Best(D(45), True),
            Best(D(44), True),
            D(45),
            Rules(target_price=D(50), notify_atl=False),
            [],
        ),
        # first check already below
        (
            Best(None, None),
            Best(D(45), True),
            None,
            Rules(target_price=D(50)),
            ["target"],
        ),
        # equal counts
        (
            Best(D(60), True),
            Best(D(50), True),
            D(50),
            Rules(target_price=D(50), notify_atl=False),
            ["target"],
        ),
        # drop %
        (
            Best(D(100), True),
            Best(D(80), True),
            D(80),
            Rules(drop_pct=20, notify_atl=False),
            ["dropped 20%"],
        ),
        (
            Best(D(100), True),
            Best(D(81), True),
            D(80),
            Rules(drop_pct=20, notify_atl=False),
            [],
        ),
        # back in stock: only false -> true, not unknown -> true
        (Best(D(10), False), Best(D(10), True), D(10), Rules(), ["Back in stock"]),
        (Best(D(10), None), Best(D(10), True), D(10), Rules(), []),
        (Best(D(10), True), Best(D(10), True), D(10), Rules(), []),
        (Best(D(10), False), Best(D(10), True), D(10), Rules(notify_stock=False), []),
        # all-time low: strictly lower than the lowest before this check; never on the first check
        (Best(D(30), True), Best(D(25), True), D(28), Rules(), ["Lowest price"]),
        (Best(D(30), True), Best(D(28), True), D(28), Rules(), []),
        (Best(None, None), Best(D(25), True), None, Rules(), []),
        # several at once
        (
            Best(D(100), False),
            Best(D(40), True),
            D(90),
            Rules(target_price=D(50), drop_pct=10),
            ["target", "dropped 60%", "Back in stock", "Lowest price"],
        ),
        # price unknown (out of stock, no price) never fires price rules
        (
            Best(D(40), True),
            Best(None, False),
            D(40),
            Rules(target_price=D(50), drop_pct=5),
            [],
        ),
    ],
)
def test_rules_fire_on_transitions_only(old, new, lowest, rules, expected):
    got = reasons(old, new, lowest, rules, "EUR")
    assert len(got) == len(expected), got
    for want, line in zip(expected, got):
        assert want in line


def test_message_is_readable():
    [msg] = reasons(
        Best(D(60), True), Best(D("45.5"), True), None, Rules(target_price=D(50)), "EUR"
    )
    assert msg == "Price is 45,50\u00a0€, at or below your target of 50,00\u00a0€"
