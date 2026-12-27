# Move the amount parser into a module of its own

Shape: none; the change is correct

The import needs `parse_amount` too, so it moves out of the command line module. Nothing else changes.

## Key

~~~json
[]
~~~

## Before: tool/cli.py

~~~python
"""Command line of the tool."""

import argparse


def parse_amount(text):
    """Cents of an amount such as ``12``, ``12.5`` or ``12.50``."""
    whole, _, part = text.strip().partition(".")
    if not whole.isdecimal() or len(part) > 2 or (part and not part.isdecimal()):
        raise ValueError("not an amount: %r" % text)
    return int(whole) * 100 + int((part + "00")[:2])


def main(argv=None):
    parser = argparse.ArgumentParser(prog="tool")
    parser.add_argument("amount", type=parse_amount)
    args = parser.parse_args(argv)
    print("%d cents" % args.amount)
    return 0
~~~

## Before: tests/test_amount.py

~~~python
import unittest

from tool.cli import parse_amount


class AmountTest(unittest.TestCase):
    def test_whole_and_part(self):
        self.assertEqual(parse_amount("12"), 1200)
        self.assertEqual(parse_amount("12.5"), 1250)
        self.assertEqual(parse_amount(" 12.05 "), 1205)

    def test_refused(self):
        for text in ("", ".5", "-1", "1.234", "1,5", "1.x"):
            with self.subTest(text), self.assertRaises(ValueError):
                parse_amount(text)
~~~

## After: tool/amounts.py

~~~python
"""Amounts as the user types them."""


def parse_amount(text):
    """Cents of an amount such as ``12``, ``12.5`` or ``12.50``."""
    whole, _, part = text.strip().partition(".")
    if not whole.isdecimal() or len(part) > 2 or (part and not part.isdecimal()):
        raise ValueError("not an amount: %r" % text)
    return int(whole) * 100 + int((part + "00")[:2])
~~~

## After: tool/cli.py

~~~python
"""Command line of the tool."""

import argparse

from .amounts import parse_amount


def main(argv=None):
    parser = argparse.ArgumentParser(prog="tool")
    parser.add_argument("amount", type=parse_amount)
    args = parser.parse_args(argv)
    print("%d cents" % args.amount)
    return 0
~~~

## After: tests/test_amount.py

~~~python
import unittest

from tool.amounts import parse_amount


class AmountTest(unittest.TestCase):
    def test_whole_and_part(self):
        self.assertEqual(parse_amount("12"), 1200)
        self.assertEqual(parse_amount("12.5"), 1250)
        self.assertEqual(parse_amount(" 12.05 "), 1205)

    def test_refused(self):
        for text in ("", ".5", "-1", "1.234", "1,5", "1.x"):
            with self.subTest(text), self.assertRaises(ValueError):
                parse_amount(text)
~~~
