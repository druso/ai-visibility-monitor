# Accounts

Each person has an account on an instance, with a role. It opens the **web app**: pages served by the MCP service, at
the service's own address, next to `/mcp`. It also connects **assistants**, such as Claude, which then read the data as
that person ([mcp.md](mcp.md)). The settings app doesn't use accounts: it keeps its shared passwords
([deployment.md](deployment.md#variables)).

The web app shows, to everyone who may read:

- **Dashboards** ([dashboards.md](dashboards.md)): the main figures, the sources and the actions to start with. The app opens
  on the first one.
- **Prompts and answers:** each prompt and engine with how many answers name you, now and in the window before; the list of
  answers with its search and filters; one answer, and one cited page, in full.
- **Configuration:** each section (brands, prompts, sites, analyses, actions, schedule, notes, deployment) as it is, with
  what needs attention in it; **Health**: how the latest collection went per engine, what runs, how any collection went, what failed, how far the LLM analyses are,
  what may skew the figures, what it costs; **History**: who changed what, when, and what differs from before (the whole stored value in a fold). To those who may configure, also the
  **Run logs**: what each run of the pipeline printed.
- **About this project:** what it is for, how it works, how far it is.

These pages only show. The dashboards are changed from an assistant; the rest of the configuration is edited, and the
pipeline started and paused, in the **settings app** (Pipeline, Data quality and Configuration, in Streamlit, at an address
of its own). With `dashboard_url` set, Configuration links to it.

There is no sign-up: an admin adds each person, who then signs in with a password, with Google, or either.

## Turning them on

- **On Postgres** they are off until the MCP service has `accounts_database_url`
  ([mcp.md](mcp.md#the-database-roles)). Without it the service has named tokens, no pages and no signing in.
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
- What `configure` opens so far: the Run logs, and changing the [dashboards](dashboards.md#changing-one) from an assistant. The rest of
  the configuration is edited in the settings app.
- **Your account** (`/account`) and signing out are for everyone with an account, whatever the role.

How access is enforced: [development.md](development.md#access).

## People

The **People** page (`/people`, for admins) lists everyone with their role, how they sign in, when they last did and how
many assistants they have connected.

- **Add:** a username, a role, and a temporary password, a Google email or both.
  - The username is the person's name in the change log and can't be changed. 2 to 32 characters: a letter, then
    lowercase letters, digits and `_ . -`. `local`, `cli`, `tick` and the names of the MCP tokens are taken: the logs
    use them for something else. So don't name a new token after a person either: the
    service then warns at its start.
- **Change:** the role and the Google email. With another email, the Google account used so far no longer works. An
  account always keeps one way to sign in.
- **Reset the password:** makes a new temporary one. The old one stops working, the person's sessions end, the
  assistants they connected are disconnected and their failed tries are forgotten. An admin who resets their own stays
  signed in, but must choose a password before going on.
- **Remove:** deletes the account with its sessions and connected assistants, so its access ends at once. The name stays
  in the change log. The settings app's shared passwords and a named token the person may have are not covered: change
  those yourself.

The last account that may manage people can be neither removed nor given a role without that permission.

**Temporary passwords** are generated, never typed by the admin. One is shown once, in the reply to the form, and works
for 7 days. What the person does with it: [Signing in](#signing-in).

Each change is a line in the change log (`config_changes`, table `accounts`): who, the username, the role and the ways
to sign in. Of an email it says only that it changed. A person who chooses a password is a line too, by themselves.

## Signing in

A page opened without a session leads to `/login`, and after signing in the person is back where they were going.

### With a password

- **Every refusal has the same text:** "Wrong username or password, or too many tries. Try again in 15 minutes." It comes
  after a whole number of seconds, so neither the text nor, to speak of, the time tells which usernames exist. The log
  says the reason ([Logs](#logs)).
- **Ten failures for one person in 15 minutes** close their password until these are 15 minutes old: until then the
  right one is refused too. So whoever knows a username can keep its password closed. Google and the sessions already
  open still work, and a reset clears the failures.
- **A temporary password** opens only the page to choose another, and signing out. Then the person goes on to where they
  were going. After its 7 days it opens nothing: an admin gives a new one.
- **A new password** has 12 characters or more and is neither the username nor the temporary one. The page asks for the
  current one too (a wrong one counts as a failure), and the person's other sessions end. Their connected assistants
  stay: someone who thinks an assistant isn't theirs disconnects it.
- **Forgotten:** an admin resets it. The service sends no email.
- **Many at once:** passwords are compared one at a time and 10 sign-ins wait for their turn; the next ones read "Too
  many people are signing in right now. Try again shortly." (503). The pages and the MCP tools don't wait with them.
  Not covered: a flood of requests with made-up session cookies waits for the same 3 connections as the pages, and slows
  them.

### With Google

The button is there when the instance has a Google client ([below](#google)).

- **The first time,** Google's address must be the one an admin gave the person, and one that Google has verified. From
  then on the account is theirs by the id Google gives it: a changed address doesn't matter, and another Google account
  with the same address stays out. Write the address as Google shows it: `a.b@gmail.com` and `ab@gmail.com` are the same
  mailbox, but not the same here.
- Google answers for an address on gmail.com or Google Workspace. For another one it only checked, once, that the person
  could read its mail. Invite such an address only if it is still theirs; it matters until their first sign-in.
- Anyone else reads "This Google account has no access here. Ask an admin to add it."
- It skips the choice of a password, even when the person has a temporary one.
- **Taking access away is removing the person.** Changing their Google email stops the next sign-in with the former
  account, not the sessions already open or the assistants connected.
- The page on Google's side can take 10 minutes, and its answer counts once, in the browser that asked. These
  sign-ins begin one at a time with 10 waiting (then 503), and at most 10,000 are kept: above that the oldest is
  dropped, and that person starts again.

### How long a session lasts

- 14 days without use, 30 days in all.
- It ends sooner on signing out, when the person is removed, when an admin resets their password, and, but for the one
  that asks, when they change it themselves.
- A changed role counts at the next page.

## Assistants

How to connect one: [mcp.md](mcp.md#using-it-each-person-once). The steps behind it, and which assistants may ask:
[mcp.md](mcp.md#signing-in).

- **Your account** (`/account`) lists the assistants you connected, since when, and when each was last used (to the
  hour). **Disconnect** ends one at once: its next call is refused.
- Connecting the same assistant again makes another connection. The former one stays on the list until it is
  disconnected or 30 days without use have passed.
- **How long it lasts:** as long as it is used at least once in 30 days. Behind that, an access token works for an hour,
  and the refresh token that gets the next one for 30 days; each use of it gives a new one.
- **It ends sooner** on Disconnect, when the person is removed, when an admin resets their password, or when a code or a
  refresh token is used twice: it may then be in two hands. A refresh token used again within 60 seconds only gives new
  tokens, since the reply to the first use may have been lost.
- So someone who steals a refresh token and uses it within that minute shares the connection, for as long as they keep
  using it, and nothing shows it. Disconnect ends it for both, as do a password reset by an admin and removing the
  person.
- Signing out, the end of a session and a new password of one's own leave it as it is.
- **What it may do** is what the role of the person allows at each call, not at the moment they allowed it.
- The name is what the assistant calls itself, in plain letters: anything else in it is left out.

## Google

One client per instance. It is optional: without one there is only the password. In the
[Google Cloud console](https://console.cloud.google.com), with the Google account that will look after it:

1. **A project:** the project list at the top › **New project**, a name, **Create**. Then select it.
2. **The consent screen:** menu › **Google Auth Platform** › **Branding** › **Get started**.
   - App name (e.g. the brand and "AI visibility") and your address as user support email › **Next**.
   - Audience: **External** › **Next**.
   - Your address as contact › **Next**, agree to the policy › **Continue** › **Create**.
   - No logo: a logo needs a review by Google.
3. **The domain:** still on **Branding**, under **Authorized domains**, add the service's own: `example.com` for
   `geo.example.com`, but the whole `geo.up.railway.app` for an address of Railway's. **Save**. Not needed for a local
   run.
4. **What it asks for:** **Data Access** › **Add or remove scopes**: `openid` and `.../auth/userinfo.email`, no other ›
   **Update** › **Save**. Neither is sensitive, so no review is needed.
5. **Publish it:** **Audience** › **Publish app** › **Confirm**. The publishing status is then "In production". If the
   console wants a home page and a privacy policy first and you have none to give, leave it in "Testing": Google limits
   that to a list of test users, but not for an app that asks for these two scopes alone.
6. **The client:** **Clients** › **Create client**, type **Web application**, a name. Under **Authorized redirect
   URIs**, not the JavaScript origins, **Add URI**: `https://<the service's domain>/login/google/callback`, exactly ›
   **Create**.
7. **Copy the client ID and the client secret now:** the secret is shown only this once. If it is lost, open the client
   › **Add secret**, and disable the old one once the service has the new one.
8. Set `google_client_id` and `google_client_secret` on the MCP service, and redeploy it. Its first lines say
   "sign-in with Google on". One without the other stops the start.

Then sign in once with an account that is invited and once with one that isn't.

- The callback address is `mcp_public_host` with `https://` before it and `/login/google/callback` after. For a local
  run it is `http://127.0.0.1:8000/login/google/callback`, with the port of `mcp_public_host`: Google allows http on
  this computer only.
- **Error `redirect_uri_mismatch`** on Google's page: the address in step 6 isn't exactly that one, or was saved a
  moment ago. Google says a change can take from 5 minutes to a few hours.
- **Before the service's domain changes,** add the new callback address to the client, and the new domain in step 3.
- Without a review, Google's page may name the service by its domain instead of the app name.
- Google deletes a client that nobody used for six months, after an email to the contact address.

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

The admin then signs in at the service's address with that password and chooses their own.

## What is stored

Eight tables ([database.md](database.md#tables)):

- **`accounts`:** the username, the role, the password's hash, until when a temporary one works, the Google email,
  Google's id of the account, when it was made and last used.
- **`sessions`:** one row per signed-in browser, for 30 days at most. The cookie holds a random value; the table only
  its SHA-256.
- **`signin_failures`:** whose password was tried and when, at most 10 rows a person. A name that is nobody's leaves no
  row, since people type passwords there by mistake.
- **`pending_signins`:** a sign-in that Google hasn't answered yet, for 10 minutes.
- **`oauth_clients`:** an assistant's registration: its name, its return addresses and, when it has one, its secret as
  it is: it opens nothing without a token. One without a connection goes after 30 days.
- **`oauth_requests`:** a request that nobody has answered yet, for 10 minutes.
- **`oauth_grants`:** a connection: whose, which assistant, since when, last used.
- **`oauth_tokens`:** its codes and tokens until they expire, used refresh tokens included, to notice a second use. Only
  their SHA-256.

Old rows are deleted as new ones come. Google's own tokens are read once and never stored.

Passwords are hashed with scrypt (n = 2^15, r = 8, p = 3, a 16-byte salt). The parameters are stored with each hash, so
they can be raised later. A hash takes about 32 MB and a third of a second; the service makes one at a time.

**These tables never leave the database** (`db.PRIVATE`): no export, no copy to Postgres and no local file put aside by
a restore holds a row of them. After a restore or a copy, make the first admin again with the command.

## Logs

The web app writes one JSON line on stdout, with the time, the username, the route, the status and the reason, for:

- a page or form refused because the role doesn't allow it, or because the form comes from another site or an earlier
  session, is too long or can't be read (403, 413, 400);
- an assistant that wasn't registered for its return address, with its name and that address, without its query (400);
- a code or a refresh token used a second time, or of a connection that has ended, with the assistant's name (400);
- an assistant's request that couldn't be answered, because too many waited or the database failed (503);
- a sign-in that failed, with the reason (400, 403), or was put off because too many came at once (503). The username is
  in the reason only when it is somebody's: "wrong password for ada", else "no such username";
- an error (500).

It writes none for a sign-in, an assistant allowed, refused or disconnected, a page opened without a session, which
leads to the login page, an address that doesn't exist (404), a wrong method (405), a sign-in cancelled at Google or a
change that a rule forbids, which the page itself explains. A line never holds what a form held, a cookie, a token, a
code, an email address or an error's own message, which could quote them: for an error, its type and the line of code.

The calls of the assistants have lines of their own: [mcp.md](mcp.md#running-the-service-admin), "Logs".
