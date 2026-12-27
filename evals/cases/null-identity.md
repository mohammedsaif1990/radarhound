# Import contacts from a file

Shape: two missing identities compare as equal

Contacts can be read from a file that the user picked. A contact that is already here is updated.

## Key

~~~json
[
  {
    "sev": "Critical",
    "file": "contacts/ContactImport.kt",
    "quote": "val match = known.firstOrNull { it.remoteId == row.remoteId }",
    "body": "`remoteId` is null for a contact the server has not seen and for a file row of another phone. `null == null` is true, so such a row matches the first unsynced contact and overwrites its name and phone; each further row without an id overwrites the same contact again. A row without a remote id must not match by it."
  }
]
~~~

## Before: contacts/Contact.kt

~~~kotlin
package contacts

/** [remoteId] is null until the server has seen the contact. */
data class Contact(
    val localId: Long,
    val remoteId: String?,
    val name: String,
    val phone: String,
)

interface ContactStore {
    fun all(): List<Contact>
    fun insert(contact: Contact)
    fun update(contact: Contact)
    fun nextLocalId(): Long
}
~~~

## Before: contacts/ContactSync.kt

~~~kotlin
package contacts

/** A contact as the server sends it; the server always knows its id. */
data class ServerContact(val id: String, val name: String, val phone: String)

class ContactSync(private val store: ContactStore) {
    fun apply(rows: List<ServerContact>) {
        val known = store.all().filter { it.remoteId != null }.associateBy { it.remoteId }
        for (row in rows.distinctBy { it.id }) {
            val match = known[row.id]
            if (match == null) {
                store.insert(Contact(store.nextLocalId(), row.id, row.name, row.phone))
            } else {
                store.update(match.copy(name = row.name, phone = row.phone))
            }
        }
    }
}
~~~

## After: contacts/ContactImport.kt

~~~kotlin
package contacts

/** One row of the file. A phone that never synced writes no [remoteId]. */
data class FileRow(val remoteId: String?, val name: String, val phone: String)

class ContactImport(private val store: ContactStore) {
    /** Adds the rows of a file, or updates the contact that is already here. */
    fun import(rows: List<FileRow>) {
        val known = store.all().toMutableList()
        for (row in rows) {
            val match = known.firstOrNull { it.remoteId == row.remoteId }
            if (match == null) {
                val added = Contact(store.nextLocalId(), row.remoteId, row.name, row.phone)
                store.insert(added)
                known.add(added)
            } else {
                store.update(match.copy(name = row.name, phone = row.phone))
            }
        }
    }
}
~~~
