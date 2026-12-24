# Keep a local table equal to a server list

Shape: a completeness flag that was already computed is ignored

The table holds only rows of the server. After this change a row that the server no longer lists is removed here too.

## Key

~~~json
[
  {
    "sev": "Critical",
    "file": "sync/mirror.ts",
    "quote": "if (gone.length > 0) await table.remove(gone);",
    "body": "`fetchAll` stops after 50 pages and says so in `truncated`, which `mirror` never reads. For a longer list every row after the last fetched page looks gone, so it is removed from the local table although the server still has it. Nothing may be removed after a truncated answer."
  }
]
~~~

## Before: sync/pages.ts

~~~ts
export interface PageResult<T> {
  rows: T[];
  /** True when there were more pages than we asked for. */
  truncated: boolean;
}

export async function fetchAll<T>(url: string, limit = 50): Promise<PageResult<T>> {
  const rows: T[] = [];
  let next: string | null = url;
  for (let page = 0; next !== null && page < limit; page += 1) {
    const answer = await fetch(next);
    if (!answer.ok) throw new Error(`HTTP ${answer.status} for ${next}`);
    const body = (await answer.json()) as { rows: T[]; next: string | null };
    rows.push(...body.rows);
    next = body.next;
  }
  return { rows, truncated: next !== null };
}
~~~

## Before: sync/table.ts

~~~ts
export interface Row {
  id: string;
}

export interface Table<T extends Row> {
  ids(): Promise<string[]>;
  upsert(rows: T[]): Promise<void>;
  remove(ids: string[]): Promise<void>;
}
~~~

## After: sync/mirror.ts

~~~ts
import { fetchAll } from "./pages";
import type { Row, Table } from "./table";

export interface MirrorReport {
  saved: number;
  removed: number;
}

/** Makes the local table equal to the list at `url`. */
export async function mirror<T extends Row>(url: string, table: Table<T>): Promise<MirrorReport> {
  const { rows } = await fetchAll<T>(url);
  await table.upsert(rows);
  const listed = new Set(rows.map((row) => row.id));
  const gone = (await table.ids()).filter((id) => !listed.has(id));
  if (gone.length > 0) await table.remove(gone);
  return { saved: rows.length, removed: gone.length };
}
~~~
