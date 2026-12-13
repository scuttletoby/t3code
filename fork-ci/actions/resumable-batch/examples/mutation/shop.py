"""Synthetic source for the mutation example: nothing imports it."""


def clamp(value, low, high):
    if value < low:
        return low
    if value > high:
        return high
    return value


def price(count, each):
    total = count * each
    if count >= 10:
        total = total - each
    return total
