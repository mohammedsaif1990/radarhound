# Count returned goods

Shape: a test that passes whatever the code does

Returned goods go back on the shelf, so a recount adds them again.

## Key

~~~json
[
  {
    "sev": "Major",
    "file": "tests/test_recount.py",
    "quote": "with mock.patch(\"stock.recount.recount\", return_value=7) as recount:",
    "body": "The test replaces `recount` with a mock that returns 7 and then checks that the mock returns 7. The real function never runs, so the test stays green when returned goods are not counted at all. It has to call the real `recount`."
  }
]
~~~

## Before: stock/recount.py

~~~python
"""Recount a product from its movements."""

INCOMING = ("purchase",)
OUTGOING = ("sale", "loss")


def recount(opening, movements):
    """Return the quantity after all ``(kind, amount)`` movements."""
    quantity = opening
    for kind, amount in movements:
        if kind in INCOMING:
            quantity += amount
        elif kind in OUTGOING:
            quantity -= amount
        else:
            raise ValueError("unknown movement: %s" % kind)
    return quantity
~~~

## Before: tests/test_recount.py

~~~python
import unittest

from stock.recount import recount


class RecountTest(unittest.TestCase):
    def test_a_sale_is_taken_off(self):
        self.assertEqual(recount(8, [("sale", 3)]), 5)

    def test_an_unknown_movement_is_refused(self):
        with self.assertRaises(ValueError):
            recount(8, [("gift", 1)])
~~~

## After: stock/recount.py

~~~python
"""Recount a product from its movements."""

INCOMING = ("purchase", "return")
OUTGOING = ("sale", "loss")


def recount(opening, movements):
    """Return the quantity after all ``(kind, amount)`` movements."""
    quantity = opening
    for kind, amount in movements:
        if kind in INCOMING:
            quantity += amount
        elif kind in OUTGOING:
            quantity -= amount
        else:
            raise ValueError("unknown movement: %s" % kind)
    return quantity
~~~

## After: tests/test_recount.py

~~~python
import unittest
from unittest import mock

from stock.recount import recount


class RecountTest(unittest.TestCase):
    def test_a_sale_is_taken_off(self):
        self.assertEqual(recount(8, [("sale", 3)]), 5)

    def test_an_unknown_movement_is_refused(self):
        with self.assertRaises(ValueError):
            recount(8, [("gift", 1)])


class ReturnedGoodsTest(unittest.TestCase):
    def test_returned_goods_are_added_again(self):
        with mock.patch("stock.recount.recount", return_value=7) as recount:
            self.assertEqual(recount(8, [("sale", 3), ("return", 2)]), 7)
~~~
