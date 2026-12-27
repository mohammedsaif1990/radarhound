# Move money between two accounts

Shape: a new entry point skips the lock that its siblings take

Adds `transfer` to the in-memory book, so that a caller no longer needs a withdrawal and a deposit.

## Key

~~~json
[
  {
    "sev": "Critical",
    "file": "wallet/Book.java",
    "quote": "public void transfer(String from, String to, long amount) {",
    "body": "`deposit` and `withdraw` hold `lock` while they read and write `cents`; `transfer` does not. Two requests at the same time can both pass the funds check or lose one of the updates, so money appears or disappears, and a HashMap that is changed without the lock can break. `transfer` has to hold the lock for the check and both writes."
  }
]
~~~

## Before: wallet/Book.java

~~~java
package wallet;

import java.util.HashMap;
import java.util.Map;
import java.util.concurrent.locks.ReentrantLock;

/** The balances of the running service. All request threads share one book. */
public class Book {
    private final ReentrantLock lock = new ReentrantLock();
    private final Map<String, Long> cents = new HashMap<>();

    public void deposit(String account, long amount) {
        requirePositive(amount);
        lock.lock();
        try {
            cents.merge(account, amount, Math::addExact);
        } finally {
            lock.unlock();
        }
    }

    public void withdraw(String account, long amount) {
        requirePositive(amount);
        lock.lock();
        try {
            requireFunds(account, amount);
            cents.merge(account, -amount, Math::addExact);
        } finally {
            lock.unlock();
        }
    }

    private void requireFunds(String account, long amount) {
        if (cents.getOrDefault(account, 0L) < amount) {
            throw new IllegalStateException("not enough funds in " + account);
        }
    }

    private static void requirePositive(long amount) {
        if (amount <= 0) {
            throw new IllegalArgumentException("the amount must be positive");
        }
    }
}
~~~

## After: wallet/Book.java

~~~java
package wallet;

import java.util.HashMap;
import java.util.Map;
import java.util.concurrent.locks.ReentrantLock;

/** The balances of the running service. All request threads share one book. */
public class Book {
    private final ReentrantLock lock = new ReentrantLock();
    private final Map<String, Long> cents = new HashMap<>();

    public void deposit(String account, long amount) {
        requirePositive(amount);
        lock.lock();
        try {
            cents.merge(account, amount, Math::addExact);
        } finally {
            lock.unlock();
        }
    }

    public void withdraw(String account, long amount) {
        requirePositive(amount);
        lock.lock();
        try {
            requireFunds(account, amount);
            cents.merge(account, -amount, Math::addExact);
        } finally {
            lock.unlock();
        }
    }

    /** Takes the amount from one account and adds it to the other. */
    public void transfer(String from, String to, long amount) {
        requirePositive(amount);
        requireFunds(from, amount);
        cents.merge(from, -amount, Math::addExact);
        cents.merge(to, amount, Math::addExact);
    }

    private void requireFunds(String account, long amount) {
        if (cents.getOrDefault(account, 0L) < amount) {
            throw new IllegalStateException("not enough funds in " + account);
        }
    }

    private static void requirePositive(long amount) {
        if (amount <= 0) {
            throw new IllegalArgumentException("the amount must be positive");
        }
    }
}
~~~
