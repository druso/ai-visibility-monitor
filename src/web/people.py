"""The people pages: the list with the form that adds someone, and one page per person to change, reset or remove them.
The rules are in accounts/people.py; what they refuse is shown on the page the form came from."""
from datetime import datetime, timezone

from accounts import database, grants, passwords, people, roles
from web.browser import to


async def show(visit, refused=None):
    everyone, assistants = await database.run(lambda con: (people.everyone(con), grants.counts(con)))
    return visit.render("people.html", 400 if refused else 200, people=[described(p) for p in everyone],
                        assistants=assistants, roles=list(roles.ROLES), refused=refused, form=visit.form)


async def add(visit):
    username = visit.form.get("username", "").strip().lower()
    password = passwords.temporary() if visit.form.get("password") else None
    try:
        await database.run(people.add, visit.session.username, username, visit.form.get("role"),
                           await _hashed(password), visit.form.get("google_email"), visit.site.token_names)
    except people.Refused as e:
        return await show(visit, str(e))
    return _password_page(visit, username, password) if password else to("/people")


async def show_one(visit, refused=None):
    person = await database.run(people.find, visit.request.path_params["username"])
    if person is None:
        return visit.not_found("There is no such person.")
    return visit.render("person.html", 400 if refused else 200, person=described(person), roles=list(roles.ROLES),
                        refused=refused)


async def change(visit):
    try:
        await database.run(people.change, visit.session.username, visit.request.path_params["username"],
                           visit.form.get("role"), visit.form.get("google_email"))
    except people.Refused as e:
        return await show_one(visit, str(e))
    return to("/people")


async def reset(visit):
    username, password = visit.request.path_params["username"], passwords.temporary()
    try:
        await database.run(people.reset, visit.session.username, username, await _hashed(password),
                           visit.session.id_hash)
    except people.Refused as e:
        return await show_one(visit, str(e))
    return _password_page(visit, username, password)


async def remove(visit):
    username = visit.request.path_params["username"]
    if visit.form.get("confirm", "").strip().lower() != username:
        return await show_one(visit, f"To remove this person, type their username: {username}")
    try:
        await database.run(people.remove, visit.session.username, username)
    except people.Refused as e:
        return await show_one(visit, str(e))
    return to("/people")


async def _hashed(password):
    """Hashed before a connection is opened. It waits its turn even when the line of the sign-ins is full."""
    return await passwords.line.run(passwords.hashed, password) if password else None


def _password_page(visit, username, password):
    """The only time the password is shown: in the reply to the form, never in an address."""
    return visit.render("password.html", username=username, password=password, days=people.TEMPORARY.days)


def described(person):
    """A person as the templates show them."""
    until, last = person["password_temporary_until"], person["last_signin_at"]
    ways = []
    if person["has_password"]:
        over = until and until <= datetime.now(timezone.utc).isoformat(timespec="seconds")
        ways.append("password" if not until else "temporary password, expired" if over else
                    f"temporary password until {until[:10]}")
    if person["google_email"]:
        ways.append("Google" if person["google_bound"] else "Google, not used yet")
    return {**person, "known_role": person["role"] in roles.ROLES, "ways": ways,
            "last_signin": at(last) if last else "never"}


def at(moment):
    """A stored time as the pages show it."""
    return f"{moment[:16].replace('T', ' ')} UTC"
