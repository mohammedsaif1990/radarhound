# Switch the branch without leaving the list

Shape: replaced data does not reset the selection that points into it

The list can show the items of another branch without being opened again.

## Key

~~~json
[
  {
    "sev": "Major",
    "file": "ui/listState.ts",
    "quote": "return { ...state, branch: action.branch, items: action.items };",
    "body": "`branchChanged` replaces the items but keeps `selectedId`, which still names an item of the previous branch. Ids are unique across branches, so `deleteSelected` then deletes an item that is no longer on the screen. `loaded` resets the selection; `branchChanged` has to do the same."
  }
]
~~~

## Before: ui/listState.ts

~~~ts
export interface Item {
  /** Unique across all branches. */
  id: string;
  name: string;
}

export interface ListState {
  branch: string;
  items: Item[];
  selectedId: string | null;
}

export type Action =
  | { type: "loaded"; items: Item[] }
  | { type: "selected"; id: string };

export function reduce(state: ListState, action: Action): ListState {
  switch (action.type) {
    case "loaded":
      return { ...state, items: action.items, selectedId: null };
    case "selected":
      return { ...state, selectedId: action.id };
  }
}
~~~

## Before: ui/deleteSelected.ts

~~~ts
import type { ListState } from "./listState";

export interface ItemApi {
  remove(id: string): Promise<void>;
}

/** Runs when the user presses Delete. */
export async function deleteSelected(state: ListState, api: ItemApi): Promise<void> {
  if (state.selectedId === null) return;
  await api.remove(state.selectedId);
}
~~~

## After: ui/listState.ts

~~~ts
export interface Item {
  /** Unique across all branches. */
  id: string;
  name: string;
}

export interface ListState {
  branch: string;
  items: Item[];
  selectedId: string | null;
}

export type Action =
  | { type: "loaded"; items: Item[] }
  | { type: "branchChanged"; branch: string; items: Item[] }
  | { type: "selected"; id: string };

export function reduce(state: ListState, action: Action): ListState {
  switch (action.type) {
    case "loaded":
      return { ...state, items: action.items, selectedId: null };
    case "branchChanged":
      return { ...state, branch: action.branch, items: action.items };
    case "selected":
      return { ...state, selectedId: action.id };
  }
}
~~~
