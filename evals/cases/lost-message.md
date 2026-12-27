# Cancel an order from its form

Shape: a message is sent just before the screen closes

The order form gets a Cancel button. The user is told what the cancellation costs.

## Key

~~~json
[
  {
    "sev": "Major",
    "file": "form/OrderFormModel.kt",
    "quote": "events.send(Event.Message(\"The cancellation costs $fee.\"))",
    "body": "`Close` leaves the screen at once and takes an open message with it. `cancel` sends the fee and then `Close` without waiting for `messageRead`, so the user never sees that the cancellation costs money. `save` waits for the message to be read first."
  }
]
~~~

## Before: form/FormEvents.kt

~~~kotlin
package form

import kotlinx.coroutines.channels.Channel
import kotlinx.coroutines.flow.receiveAsFlow

sealed interface Event {
    data class Message(val text: String) : Event

    /** Leaves the screen at once; an open message goes with it. */
    data object Close : Event
}

class FormEvents {
    private val queue = Channel<Event>(Channel.UNLIMITED)
    private val read = Channel<Unit>(Channel.UNLIMITED)

    /** What the screen shows, in this order. */
    val events = queue.receiveAsFlow()

    suspend fun send(event: Event) = queue.send(event)

    /** The screen calls this when the user closes a message. */
    fun onMessageClosed() {
        read.trySend(Unit)
    }

    /** Returns when the user has closed the last message. */
    suspend fun messageRead() = read.receive()
}
~~~

## Before: form/OrderGateway.kt

~~~kotlin
package form

interface OrderGateway {
    /** Returns a warning for the user, or null. */
    suspend fun save(orderId: String, note: String): String?

    /** Returns the fee in whole euros; 0 when the cancellation is free. */
    suspend fun cancel(orderId: String): Int
}
~~~

## Before: form/OrderFormModel.kt

~~~kotlin
package form

class OrderFormModel(
    private val orderId: String,
    private val orders: OrderGateway,
    private val events: FormEvents,
) {
    suspend fun save(note: String) {
        val warning = orders.save(orderId, note)
        if (warning != null) {
            events.send(Event.Message(warning))
            events.messageRead()
        }
        events.send(Event.Close)
    }
}
~~~

## After: form/OrderFormModel.kt

~~~kotlin
package form

class OrderFormModel(
    private val orderId: String,
    private val orders: OrderGateway,
    private val events: FormEvents,
) {
    suspend fun save(note: String) {
        val warning = orders.save(orderId, note)
        if (warning != null) {
            events.send(Event.Message(warning))
            events.messageRead()
        }
        events.send(Event.Close)
    }

    suspend fun cancel() {
        val fee = orders.cancel(orderId)
        if (fee > 0) {
            events.send(Event.Message("The cancellation costs $fee."))
        }
        events.send(Event.Close)
    }
}
~~~
