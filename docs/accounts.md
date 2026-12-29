# Accounts

Each person has an account on an instance, with a role. It opens the **web app**: pages served by the MCP service, at
the service's own address, next to `/mcp`. The dashboard doesn't use accounts: it keeps its shared passwords
([deployment.md](deployment.md#variables)). Nor do assistants: they connect with a named token ([mcp.md](mcp.md)).

There is no sign-up: an admin adds each person. **There is no sign-in page yet**, so accounts can be made, but nobody
can open the pages.

## Turning them on

- **On Postgres** they are off until the MCP service has `accounts_database_url`
  ([mcp.md](mcp.md#the-database-roles)). Without it the service has named tokens and no pages.
- **On SQLite** (a local run) they are always on, in the same file. `accounts_database_url` isn't read there, so a local
  run never writes a hosted instance's accounts.

Steps for a hosted instance: [deployment.md](deployment.md#services), "First-time setup".

## Roles

| Role | `read`: see the data | `configure`: edit all the configuration | `people`: add, change and remove people |
|---|---|---|---|
| reader | yes | | |
| editor | yes | yes | |
| admin | yes | yes | yes |

- The table is `ROLES` in `src/accounts/roles.py`, the same for every instance. The code asks for a permission and never
  for a role, so a new role, or a permission moved, is an edit there and nowhere else. Renaming a role also needs the
  accounts that have it updated (`accounts.role`).
- An account whose role the code doesn't know may do nothing. The People page shows it, and an admin gives it another.
- No page asks for `configure` yet: the configuration is edited in the dashboard.

How access is enforced: [development.md](development.md#access).

## People

The **People** page (`/people`, for admins) lists everyone with their role, how they sign in and when they last did.

- **Add:** a username, a role, and a temporary password, a Google email or both.
  - The username is the person's name in the change log and can't be changed. 2 to 32 characters: a letter, then
    lowercase letters, digits and `_ . -`. `local`, `cli`, `tick` and the names of the MCP tokens are taken: the logs
    use them for something else. So don't name a new token after a person either: the
    service then warns at its start.
- **Change:** the role and the Google email. With another email, the Google account used so far no longer works. An
  account always keeps one way to sign in.
- **Reset the password:** makes a new temporary one; the old one stops working.
- **Remove:** deletes the account with its sessions, so its access ends at once. The name stays in the change log. The
  dashboard's shared passwords and a named token the person may have are not covered: change those yourself.

The last account that may manage people can be neither removed nor given a role without that permission.

**Temporary passwords** are generated, never typed by the admin. One is shown once, in the reply to the form, and works
for 7 days.

Each change is a line in the change log (`config_changes`, table `accounts`): who, the username, the role and the ways
to sign in. Of an email it says only that it changed.

## The first admin

`src/people.py` works on the database the environment names, without the web app:

```bash
.venv/bin/python src/people.py add-admin USERNAME   # a new admin; prints a temporary password
.venv/bin/python src/people.py reset USERNAME       # a new temporary password, when every admin is locked out
.venv/bin/python src/people.py list                 # usernames, roles, ways to sign in
```

For a hosted instance, run it with the admin URL ([deployment.md](deployment.md#services), "Database URLs"), **from a
checkout of the version that is deployed**: like any script it applies a newer schema to the database it opens. The
first line it prints says which database that is. The change log names it `cli`.

## What is stored

Two tables ([database.md](database.md#tables)):

- **`accounts`:** the username, the role, the password's hash, until when a temporary one works, the Google email,
  Google's id of the account, when it was made and last used.
- **`sessions`:** one row per signed-in browser, for 30 days at most. The cookie holds a random value; the table only
  its SHA-256.

Passwords are hashed with scrypt (n = 2^15, r = 8, p = 3, a 16-byte salt). The parameters are stored with each hash, so
they can be raised later. A hash takes about 32 MB and a third of a second; a process makes one at a time.

**These tables never leave the database** (`db.PRIVATE`): no export, no copy to Postgres and no local file put aside by
a restore holds a row of them. After a restore or a copy, make the first admin again with the command.

## Logs

The web app writes one JSON line on stdout, with the time, the username, the route, the status and the reason, for:

- a page or form refused because the role doesn't allow it, or because the form comes from another site or an earlier
  session, is too long or can't be read (403, 413, 400);
- an error (500).

It writes none for a page opened without a session (401), an address that doesn't exist (404), a wrong method (405) or a
change that a rule forbids, which the page itself explains. A line never holds what a form held, a cookie, an email
address or an error's own message, which could quote them: for an error, its type and the line of code.
