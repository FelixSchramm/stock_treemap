# Owner approval for new registrations (#601)

1. Identity store, schema 2: add table `account_approval` (state, name, email, created_at) next to the
   unchanged ID mapping. No row means waiting, so version 1 accounts are not let in silently.
2. Session layer: read the state on every request; `require_user` needs `approved`; blocked sessions are
   dropped and a blocked exchange gets 423. The configured owner needs no approval.
3. Owner-only `/accounts` page and `/api/accounts` routes, registered with sign-in only.
4. Waiting and rejected texts in the existing account view of the public page.

Verify: offline tests with synthetic users for each acceptance criterion, browser check at 390 px.
