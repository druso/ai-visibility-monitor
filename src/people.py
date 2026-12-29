"""The people who may sign in, from the command line: the first admin, and the way back in when every admin is locked
out. The rest is on the web app's People page (docs/accounts.md).

It works on the database the environment names (DATABASE_URL, else the local SQLite file). For a hosted one that is the
admin URL, from a checkout of the version that is deployed: like any script it applies a newer schema.

    python src/people.py add-admin USERNAME   # a new admin, with a temporary password that it prints
    python src/people.py reset USERNAME       # a new temporary password
    python src/people.py list                 # usernames, roles, ways to sign in
"""
import argparse
import sys

import config
from accounts import passwords, people, roles
from mcpserver import server
from storage import db


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("add-admin").add_argument("username")
    sub.add_parser("reset").add_argument("username")
    sub.add_parser("list")
    args = ap.parse_args()
    username = getattr(args, "username", "").strip().lower()
    print(f"people: on {db.location()}", file=sys.stderr)
    password = passwords.temporary() if args.cmd != "list" else None
    hashed = passwords.hashed(password) if password else None
    con = db.connect()
    try:
        if args.cmd == "list":
            for p in people.everyone(con):
                print(f"{p['username']}  {p['role']}  {', '.join(people.ways(p))}")
            return
        if args.cmd == "add-admin":
            people.add(con, people.CLI, username, roles.ADMIN, hashed,
                       reserved=server.parse_tokens(config.secret("mcp_tokens")))
        else:
            people.reset(con, people.CLI, username, hashed)
        con.commit()
    except ValueError as e:   # people.Refused, or mcp_tokens that can't be read
        sys.exit(f"people: {e}")
    finally:
        con.close()
    print(f"Temporary password for {username}, for {people.TEMPORARY.days} days, shown only now: {password}")


if __name__ == "__main__":
    main()
