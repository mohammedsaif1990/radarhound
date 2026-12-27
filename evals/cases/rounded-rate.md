# Spread a freight bill over its parcels

Shape: a rate is rounded before it is multiplied

Each parcel gets its part of the freight bill, by weight. The parts are booked as costs.

## Key

~~~json
[
  {
    "sev": "Major",
    "file": "freight/split.py",
    "quote": "per_gram = (bill / weight).quantize(Decimal(\"0.0001\"), ROUND_HALF_UP)",
    "body": "The price of a gram is rounded to four places and then multiplied by thousands of grams, so the rounding error grows with the weight. A bill of 100.00 over three parcels of 10 kg gives 0.0033 a gram and 33.00 a parcel: 99.00 in all, and 1.00 of the bill is booked nowhere. The parts have to come from the exact bill, with the rest of the rounding on one parcel."
  }
]
~~~

## Before: freight/model.py

~~~python
"""Parcels of a delivery."""

from dataclasses import dataclass
from decimal import Decimal


@dataclass
class Parcel:
    id: int
    grams: int
    freight: Decimal = Decimal("0.00")
~~~

## Before: freight/booking.py

~~~python
"""Freight costs in the books."""


def book_freight(ledger, bill, parcels):
    """Move a paid freight bill to the costs of its parcels.

    The bill is on the clearing account already; the parcels' parts take it
    off again, so the account must end at zero.
    """
    for parcel in parcels:
        ledger.move("freight clearing", "parcel %d" % parcel.id, parcel.freight)
~~~

## After: freight/split.py

~~~python
"""Spread a freight bill over the parcels it was paid for."""

from decimal import ROUND_HALF_UP, Decimal

CENT = Decimal("0.01")


def split_freight(bill, parcels):
    """Set each parcel's part of ``bill``, by weight."""
    weight = sum(parcel.grams for parcel in parcels)
    if weight <= 0:
        raise ValueError("the parcels have no weight")
    per_gram = (bill / weight).quantize(Decimal("0.0001"), ROUND_HALF_UP)
    for parcel in parcels:
        parcel.freight = (per_gram * parcel.grams).quantize(CENT, ROUND_HALF_UP)
~~~
