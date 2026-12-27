# Create invoices

Shape: a number is taken before a check that can still refuse

Saves an invoice with its lines, after the credit check that orders already use.

## Key

~~~json
[
  {
    "sev": "Major",
    "file": "billing/invoices.py",
    "quote": "number = next_number(connection, today.year)",
    "body": "`next_number` commits the number at once, and a number that is taken must be used. It is called before `check_credit`, which can refuse the customer. Every refused invoice leaves a gap in the numbers. The number has to be taken after all checks."
  }
]
~~~

## Before: billing/numbers.py

~~~python
"""Invoice numbers."""


def next_number(connection, year):
    """Take the next invoice number of a year.

    The number is committed at once, so that two tills never wait for each
    other. The tax office allows no gaps: a number that is taken must be used.
    """
    last = connection.execute(
        "UPDATE counter SET last = last + 1 WHERE year = ? RETURNING last",
        (year,)).fetchone()[0]
    connection.commit()
    return "%d-%05d" % (year, last)
~~~

## Before: billing/credit.py

~~~python
"""Credit limits. Amounts are whole cents."""


class CreditRefused(Exception):
    """The customer would owe more than allowed."""


def check_credit(connection, customer_id, amount):
    """Raise CreditRefused when ``amount`` more is over the limit."""
    owed, limit = connection.execute(
        "SELECT owed, credit_limit FROM customer WHERE id = ?",
        (customer_id,)).fetchone()
    if owed + amount > limit:
        raise CreditRefused("customer %d owes %d of %d" % (
            customer_id, owed, limit))
~~~

## After: billing/invoices.py

~~~python
"""Invoices. Amounts are whole cents."""

from dataclasses import dataclass

from .credit import check_credit
from .numbers import next_number


@dataclass(frozen=True)
class Line:
    product_id: int
    quantity: int
    price: int


def create_invoice(connection, customer_id, lines, today):
    """Save an invoice and return its number."""
    if not lines:
        raise ValueError("an invoice needs at least one line")
    number = next_number(connection, today.year)
    total = sum(line.quantity * line.price for line in lines)
    check_credit(connection, customer_id, total)
    connection.execute(
        "INSERT INTO invoice (number, customer_id, day, total) "
        "VALUES (?, ?, ?, ?)", (number, customer_id, today.isoformat(), total))
    connection.executemany(
        "INSERT INTO invoice_line (number, product_id, quantity, price) "
        "VALUES (?, ?, ?, ?)",
        [(number, line.product_id, line.quantity, line.price)
         for line in lines])
    connection.execute(
        "UPDATE customer SET owed = owed + ? WHERE id = ?",
        (total, customer_id))
    connection.commit()
    return number
~~~
