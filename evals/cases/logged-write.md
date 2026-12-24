# Close a business day

Shape: success is reported after a part failed and was only logged

`close_day` posts the totals of a day to the ledger and marks the day as closed. The screen hides closed days.

## Key

~~~json
[
  {
    "sev": "Critical",
    "file": "shop/day.py",
    "quote": "LOG.warning(\"posting %s of %s failed: %s\", account, day, exc)",
    "body": "When the ledger refuses an entry, `close_day` only logs it, marks the day as closed and returns True. The day disappears from the screen while its sales or refunds are missing in the ledger, and nothing posts them later. A refused entry must leave the day open and reach the caller."
  }
]
~~~

## Before: shop/ledger.py

~~~python
"""Cash ledger."""


class LedgerError(Exception):
    """The ledger refused an entry."""


def post(connection, day, account, amount):
    """Add one entry; raises LedgerError when the day's period is locked."""
    locked = connection.execute(
        "SELECT 1 FROM locked_period WHERE ? BETWEEN first_day AND last_day",
        (day,)).fetchone()
    if locked:
        raise LedgerError("the period of %s is locked" % day)
    connection.execute(
        "INSERT INTO ledger (day, account, amount) VALUES (?, ?, ?)",
        (day, account, amount))
~~~

## Before: shop/day.py

~~~python
"""Business days. Amounts are whole cents."""


def totals(connection, day):
    """Return the sales and the refunds of a day."""
    return connection.execute(
        "SELECT COALESCE(SUM(CASE WHEN kind = 'sale' THEN amount END), 0), "
        "COALESCE(SUM(CASE WHEN kind = 'refund' THEN amount END), 0) "
        "FROM receipt WHERE day = ?", (day,)).fetchone()


def is_closed(connection, day):
    row = connection.execute(
        "SELECT closed FROM business_day WHERE day = ?", (day,)).fetchone()
    return bool(row and row[0])
~~~

## After: shop/day.py

~~~python
"""Business days. Amounts are whole cents."""

import logging

from . import ledger

LOG = logging.getLogger(__name__)


def totals(connection, day):
    """Return the sales and the refunds of a day."""
    return connection.execute(
        "SELECT COALESCE(SUM(CASE WHEN kind = 'sale' THEN amount END), 0), "
        "COALESCE(SUM(CASE WHEN kind = 'refund' THEN amount END), 0) "
        "FROM receipt WHERE day = ?", (day,)).fetchone()


def is_closed(connection, day):
    row = connection.execute(
        "SELECT closed FROM business_day WHERE day = ?", (day,)).fetchone()
    return bool(row and row[0])


def close_day(connection, day):
    """Post the day's totals and close it; True when the day is closed."""
    if is_closed(connection, day):
        return True
    sales, refunds = totals(connection, day)
    for account, amount in (("sales", sales), ("refunds", -refunds)):
        try:
            ledger.post(connection, day, account, amount)
        except ledger.LedgerError as exc:
            LOG.warning("posting %s of %s failed: %s", account, day, exc)
    connection.execute(
        "INSERT INTO business_day (day, closed) VALUES (?, 1) "
        "ON CONFLICT (day) DO UPDATE SET closed = 1", (day,))
    connection.commit()
    return True
~~~
