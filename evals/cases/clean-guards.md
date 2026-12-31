# Remove local suppliers that the server no longer has

Shape: none; the change looks like known defects but handles them

A supplier without a server id was created here and has not been sent yet. It stays.
The local suppliers are read before the list is fetched, so one that is sent in
between stays as well.

## Key

~~~json
[]
~~~

## Before: suppliers/api.ts

~~~ts
export interface ServerSupplier {
  id: string;
  name: string;
}

export interface SupplierList {
  /** False when the server cut the list short. */
  complete: boolean;
  suppliers: ServerSupplier[];
}

/** An older server sends the bare list; it never cuts it short. */
export function readList(body: unknown): SupplierList {
  if (Array.isArray(body)) {
    return { complete: true, suppliers: body as ServerSupplier[] };
  }
  const { complete, suppliers } = body as SupplierList;
  return { complete, suppliers };
}
~~~

## Before: suppliers/store.ts

~~~ts
export interface LocalSupplier {
  localId: number;
  /** Null until the server has seen the supplier. */
  serverId: string | null;
  name: string;
}

export interface SupplierStore {
  all(): Promise<LocalSupplier[]>;
  /** Removes all of them, or none when it fails. */
  removeAll(localIds: number[]): Promise<void>;
}
~~~

## After: suppliers/prune.ts

~~~ts
import type { SupplierList } from "./api";
import type { SupplierStore } from "./store";

/** Removes what the server no longer has; resolves to how many. */
export async function prune(
  store: SupplierStore,
  fetchList: () => Promise<SupplierList>,
): Promise<number> {
  const before = await store.all();
  const list = await fetchList();
  if (!list.complete) return 0;
  const onServer = new Set(list.suppliers.map((supplier) => supplier.id));
  const gone = before.filter(
    (local) => local.serverId !== null && !onServer.has(local.serverId),
  );
  if (gone.length === 0) return 0;
  await store.removeAll(gone.map((local) => local.localId));
  return gone.length;
}
~~~
