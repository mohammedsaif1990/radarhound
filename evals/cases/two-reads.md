# Book the result of a stock count

Shape: two values that belong together are read at two moments

The difference between the counted and the expected quantity is booked as a movement. A product cannot be sold while it is being counted.

## Key

~~~json
[
  {
    "sev": "Major",
    "file": "stock/count.ts",
    "quote": "const moved = await db.value(MOVED, productId);",
    "body": "The opening quantity and the movements are read in two separate reads. `foldMovements` runs every few minutes and moves the movements into the opening quantity in one transaction. When it runs between the two reads, the old opening quantity is added to an empty list of movements, the expected quantity is wrong and a false difference is booked. Both reads belong in one `db.snapshot`, as in `quantityOf`."
  }
]
~~~

## Before: stock/db.ts

~~~ts
export interface Reader {
  value(sql: string, ...args: unknown[]): Promise<number>;
}

export interface Writer extends Reader {
  run(sql: string, ...args: unknown[]): Promise<void>;
}

export interface Database extends Writer {
  /** All reads inside `work` see the same moment. */
  snapshot<T>(work: (reader: Reader) => Promise<T>): Promise<T>;
  /** All writes inside `work` become visible together, or not at all. */
  transaction<T>(work: (writer: Writer) => Promise<T>): Promise<T>;
}
~~~

## Before: stock/quantity.ts

~~~ts
import type { Database } from "./db";

export const OPENING = "SELECT quantity FROM opening WHERE product_id = ?";
export const MOVED =
  "SELECT COALESCE(SUM(quantity), 0) FROM movement WHERE product_id = ?";

/** What should be on the shelf: the opening quantity plus all movements. */
export function quantityOf(db: Database, productId: string): Promise<number> {
  return db.snapshot(
    async (reader) =>
      (await reader.value(OPENING, productId)) + (await reader.value(MOVED, productId)),
  );
}

/** Runs every few minutes, so that the movement table stays small. */
export function foldMovements(db: Database, productId: string): Promise<void> {
  return db.transaction(async (writer) => {
    const moved = await writer.value(MOVED, productId);
    await writer.run(
      "UPDATE opening SET quantity = quantity + ? WHERE product_id = ?", moved, productId);
    await writer.run("DELETE FROM movement WHERE product_id = ?", productId);
  });
}
~~~

## After: stock/count.ts

~~~ts
import type { Database } from "./db";
import { MOVED, OPENING } from "./quantity";

export interface CountResult {
  expected: number;
  difference: number;
}

/** Books what the count found and returns it for the count sheet. */
export async function bookCount(
  db: Database,
  productId: string,
  counted: number,
): Promise<CountResult> {
  const opening = await db.value(OPENING, productId);
  const moved = await db.value(MOVED, productId);
  const expected = opening + moved;
  const difference = counted - expected;
  if (difference !== 0) {
    await db.run(
      "INSERT INTO movement (product_id, quantity, reason) VALUES (?, ?, 'count')",
      productId, difference);
  }
  return { expected, difference };
}
~~~
