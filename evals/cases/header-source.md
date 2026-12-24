# Print a stored statement again

Shape: a header is read from another moment than the rows under it

Customers ask for a copy of an old statement. `render` gives its text.

## Key

~~~json
[
  {
    "sev": "Major",
    "file": "statements/render.py",
    "quote": "balance = current_balance(connection, statement.customer_id)",
    "body": "The rows come from the stored statement, but the balance in the header is today's. A copy of an old month shows a balance that does not belong to its rows and differs from what the customer was sent. The statement holds its own `closing_balance`."
  }
]
~~~

## Before: statements/model.py

~~~python
"""Stored statements. Amounts are whole cents."""

from dataclasses import dataclass


@dataclass(frozen=True)
class StatementLine:
    day: str
    text: str
    amount: int


@dataclass(frozen=True)
class Statement:
    """A closed month, as it was sent to the customer."""

    customer_id: int
    customer_name: str
    month: str
    lines: tuple[StatementLine, ...]
    closing_balance: int
~~~

## Before: statements/accounts.py

~~~python
"""Customer accounts."""


def current_balance(connection, customer_id):
    """What the customer owes now, in cents."""
    return connection.execute(
        "SELECT COALESCE(SUM(amount), 0) FROM booking WHERE customer_id = ?",
        (customer_id,)).fetchone()[0]
~~~

## After: statements/render.py

~~~python
"""Statements as text, for the printer."""

from .accounts import current_balance


def money(cents):
    sign = "-" if cents < 0 else ""
    return "%s%d.%02d" % (sign, abs(cents) // 100, abs(cents) % 100)


def render(connection, statement):
    """Return the text of a stored statement."""
    balance = current_balance(connection, statement.customer_id)
    out = [
        "Statement %s" % statement.month,
        statement.customer_name,
        "Balance: %s" % money(balance),
        "",
    ]
    for line in statement.lines:
        out.append("%s  %-40s %12s" % (line.day, line.text, money(line.amount)))
    return "\n".join(out) + "\n"
~~~
