"""What each role allows. The code asks for a permission (allows()), never for a role: ROLES is the only place that
says which role has which, so a new or changed role is an edit here and nowhere else (docs/accounts.md, "Roles")."""

READ = "read"             # see the data
CONFIGURE = "configure"   # edit all the configuration
PEOPLE = "people"         # add, change and remove people
PERMISSIONS = (READ, CONFIGURE, PEOPLE)

READER, EDITOR, ADMIN = "reader", "editor", "admin"   # for code that must name one, such as the first admin's
ROLES = {
    READER: {READ},
    EDITOR: {READ, CONFIGURE},
    ADMIN: {READ, CONFIGURE, PEOPLE},
}


def allows(role, permission):
    """Whether this role has the permission. One the code doesn't know has none."""
    return permission in ROLES.get(role, ())
