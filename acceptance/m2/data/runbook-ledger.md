# Ledger connection pool

When payments time out, check the ledger database connection pool first.

1. Look for "connection slots are reserved" or "pool in use" messages from the database.
2. Compare the pool size with the number of waiting clients.
3. Find which service holds long-running connections before changing any limit.
