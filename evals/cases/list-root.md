# Import the partner's open orders

Shape: a payload whose root can be a list is read as an object

Adds the order import next to the product import.

## Key

~~~json
[
  {
    "sev": "Major",
    "file": "feeds/orders.py",
    "quote": "rows = payload.get(\"items\", [])",
    "body": "The partner answers an unfiltered request with a bare list, and `orders` is requested without a filter. A list has no `get`, so every order import ends with an AttributeError. The product import next to it handles both forms."
  }
]
~~~

## Before: feeds/http.py

~~~python
"""Small client for the partner's HTTP API."""

import json
import urllib.request

BASE = "https://partner.example/api/"


def get_json(path, token):
    """Return the decoded answer to ``GET path``.

    The partner answers an unfiltered request with a bare list, and a
    filtered one with an object whose ``items`` hold the rows.
    """
    request = urllib.request.Request(
        BASE + path, headers={"Authorization": "Bearer " + token})
    with urllib.request.urlopen(request, timeout=20) as answer:
        return json.loads(answer.read().decode("utf-8"))
~~~

## Before: feeds/store.py

~~~python
"""Where imported rows go. The caller commits."""


class Store:
    def __init__(self, connection):
        self.connection = connection

    def save_product(self, sku, name, price):
        self.connection.execute(
            "INSERT INTO product (sku, name, price) VALUES (?, ?, ?) "
            "ON CONFLICT (sku) DO UPDATE SET name = excluded.name, "
            "price = excluded.price", (sku, name, price))

    def save_order(self, number, customer, total):
        self.connection.execute(
            "INSERT INTO partner_order (number, customer, total) "
            "VALUES (?, ?, ?) ON CONFLICT (number) DO UPDATE SET "
            "customer = excluded.customer, total = excluded.total",
            (number, customer, total))
~~~

## Before: feeds/products.py

~~~python
"""Product import from the partner API."""

from .http import get_json


def import_products(store, token, group=None):
    """Save the partner's products, or those of one group; return how many."""
    path = "products" if group is None else "products?group=%d" % group
    payload = get_json(path, token)
    rows = payload if isinstance(payload, list) else payload["items"]
    for row in rows:
        store.save_product(row["sku"], row["name"], row["price"])
    return len(rows)
~~~

## After: feeds/orders.py

~~~python
"""Order import from the partner API."""

from .http import get_json


def import_orders(store, token):
    """Save every open order of the partner; return how many."""
    payload = get_json("orders", token)
    rows = payload.get("items", [])
    for row in rows:
        store.save_order(row["number"], row["customer"], row["total"])
    return len(rows)
~~~
