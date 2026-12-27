# Save an edited order

Shape: a value is resolved on only one branch

The order form can now save an order that was opened again, not only a new one.

## Key

~~~json
[
  {
    "sev": "Major",
    "file": "orders/OrderService.java",
    "quote": "store.update(draft.id(), draft.customer(), draft.warehouse(), draft.quantity());",
    "body": "The form sends no warehouse when the user picks none. `create` then takes the default warehouse, but the update branch writes the null as it is. An edited order loses its warehouse and, by the contract of OrderStore, is on no warehouse's pick list, so it is never sent. The update branch has to resolve the warehouse too."
  }
]
~~~

## Before: orders/Draft.java

~~~java
package orders;

/**
 * What the order form sends.
 *
 * @param id null for a new order
 * @param warehouse null when the user picked none
 */
public record Draft(Long id, String customer, String warehouse, int quantity) {
}
~~~

## Before: orders/OrderStore.java

~~~java
package orders;

/** An order without a warehouse is stored, but is on no warehouse's pick list. */
public interface OrderStore {
    long insert(String customer, String warehouse, int quantity);

    void update(long id, String customer, String warehouse, int quantity);
}
~~~

## Before: orders/OrderService.java

~~~java
package orders;

/** Saves what the order form sends. */
public class OrderService {
    private final OrderStore store;
    private final String defaultWarehouse;

    public OrderService(OrderStore store, String defaultWarehouse) {
        this.store = store;
        this.defaultWarehouse = defaultWarehouse;
    }

    public long create(Draft draft) {
        String warehouse = draft.warehouse() != null ? draft.warehouse() : defaultWarehouse;
        return store.insert(draft.customer(), warehouse, draft.quantity());
    }
}
~~~

## After: orders/OrderService.java

~~~java
package orders;

/** Saves what the order form sends. */
public class OrderService {
    private final OrderStore store;
    private final String defaultWarehouse;

    public OrderService(OrderStore store, String defaultWarehouse) {
        this.store = store;
        this.defaultWarehouse = defaultWarehouse;
    }

    public long create(Draft draft) {
        String warehouse = draft.warehouse() != null ? draft.warehouse() : defaultWarehouse;
        return store.insert(draft.customer(), warehouse, draft.quantity());
    }

    /** Creates a new order, or updates the one that the form had opened. */
    public long save(Draft draft) {
        if (draft.id() == null) {
            return create(draft);
        }
        store.update(draft.id(), draft.customer(), draft.warehouse(), draft.quantity());
        return draft.id();
    }
}
~~~
