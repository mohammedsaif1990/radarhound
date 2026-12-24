# Pay an order by card

Shape: a failure goes on like a success

The till can charge a card. A refused card is shown to the cashier.

## Key

~~~json
[
  {
    "sev": "Critical",
    "file": "till/pay.js",
    "quote": "console.warn(\"terminal:\", error.message);",
    "body": "`charge` rejects when the terminal does not answer. The catch block only logs that and goes on, so the order is marked as paid and a receipt is printed although no approval ever came. A failed call has to end like a refused card."
  }
]
~~~

## Before: till/terminal.js

~~~js
/** The card terminal on the counter. */
export class Terminal {
  constructor(address) {
    this.address = address;
  }

  /**
   * Asks for a card payment of `cents`.
   * Resolves to `{ approved, code }`; rejects when the terminal does not answer.
   */
  async charge(cents) {
    const answer = await fetch(`http://${this.address}/charge`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ cents }),
      signal: AbortSignal.timeout(90000),
    });
    if (!answer.ok) throw new Error(`terminal answered ${answer.status}`);
    return answer.json();
  }
}
~~~

## Before: till/orders.js

~~~js
/** The orders of this till. */
export class Orders {
  constructor(db, printer) {
    this.db = db;
    this.printer = printer;
  }

  async markPaid(orderId) {
    await this.db.run("UPDATE orders SET paid = 1 WHERE id = ?", orderId);
  }

  async printReceipt(orderId) {
    const order = await this.db.get("SELECT * FROM orders WHERE id = ?", orderId);
    await this.printer.print(`Order ${order.id}\nPaid: ${(order.cents / 100).toFixed(2)}\n`);
  }
}
~~~

## After: till/pay.js

~~~js
/**
 * Charges the order to a card and finishes it.
 * Resolves to `{ paid, message }`; the cashier sees the message.
 */
export async function payByCard(order, terminal, orders) {
  try {
    const answer = await terminal.charge(order.cents);
    if (!answer.approved) {
      return { paid: false, message: `Card refused (${answer.code})` };
    }
  } catch (error) {
    console.warn("terminal:", error.message);
  }
  await orders.markPaid(order.id);
  await orders.printReceipt(order.id);
  return { paid: true, message: "" };
}
~~~
