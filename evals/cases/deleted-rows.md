# Create the yearly renewal invoices

Shape: a status check that forgets the deleted flag

Creates one renewal invoice for every active member who has none for that year. The nightly job mails new invoices.

## Key

~~~json
[
  {
    "sev": "Major",
    "file": "members/renewal.py",
    "quote": "\"WHERE member.status = 'active' AND invoice.id IS NULL \"",
    "body": "Deleting a member only sets `deleted_at`; `status` stays 'active'. The query checks the status alone, so deleted members get a renewal invoice and the nightly job mails it to them. Every other member query also asks for `deleted_at IS NULL`."
  }
]
~~~

## Before: members/queries.py

~~~python
"""Member queries.

Deleting a member only sets ``deleted_at``, so that old invoices keep their
name. ``status`` stays as it was.
"""


def find_member(connection, member_id):
    return connection.execute(
        "SELECT id, name, email FROM member "
        "WHERE id = ? AND deleted_at IS NULL", (member_id,)).fetchone()


def count_active(connection):
    return connection.execute(
        "SELECT COUNT(*) FROM member "
        "WHERE status = 'active' AND deleted_at IS NULL").fetchone()[0]


def delete_member(connection, member_id, now):
    connection.execute(
        "UPDATE member SET deleted_at = ? WHERE id = ?", (now, member_id))
    connection.commit()
~~~

## After: members/renewal.py

~~~python
"""Yearly renewal invoices."""


def due_members(connection, year):
    """Ids of the active members without a renewal invoice for ``year``."""
    rows = connection.execute(
        "SELECT member.id FROM member "
        "LEFT JOIN invoice ON invoice.member_id = member.id "
        "AND invoice.kind = 'renewal' AND invoice.year = ? "
        "WHERE member.status = 'active' AND invoice.id IS NULL "
        "ORDER BY member.id", (year,)).fetchall()
    return [row[0] for row in rows]


def create_renewals(connection, year, fee_cents):
    """Create the missing invoices in one transaction; return how many."""
    members = due_members(connection, year)
    for member_id in members:
        connection.execute(
            "INSERT INTO invoice (member_id, kind, year, amount_cents) "
            "VALUES (?, 'renewal', ?, ?)", (member_id, year, fee_cents))
    connection.commit()
    return len(members)
~~~
