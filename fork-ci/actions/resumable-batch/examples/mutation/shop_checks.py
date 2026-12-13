"""The example's tests. `price` is never checked at exactly 10, so one planted bug survives."""


def clamp(shop):
    assert shop['clamp'](-1, 0, 9) == 0
    assert shop['clamp'](12, 0, 9) == 9
    assert shop['clamp'](5, 0, 9) == 5


def price(shop):
    assert shop['price'](2, 3) == 6
    assert shop['price'](20, 3) == 57
