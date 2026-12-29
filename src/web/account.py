"""Your account: your role, your ways to sign in, and a new password. While yours is a temporary one, this page and
signing out are all that opens (web/app.py)."""
from accounts import database, passwords, people, signin
from accounts.line import Busy
from web import browser
from web.people import described

WRONG = "That is not your current password, or there were too many tries. Try again in 15 minutes."
BUSY = "The service is busy. Try again shortly."


async def show(visit, refused=None, status=200, changed=False):
    person = await database.run(people.find, visit.session.username)
    if person is None:   # removed since the guard looked
        return browser.to("/login")
    asked = visit.form if visit.form else visit.request.query_params
    return visit.render("account.html", status, person=described(person), refused=refused, changed=changed,
                        next=browser.safe_next(asked.get("next")), shortest=passwords.MIN_LENGTH)


async def change_password(visit):
    current, new = visit.form.get("current", ""), visit.form.get("new", "")
    try:
        if new != visit.form.get("again", ""):
            raise people.Refused("The two new passwords are not the same.")
        await database.run(people.check_new_password, visit.session, current, new)
        with passwords.line.place():
            tried = await database.run(signin.attempt, visit.session.username)
            right = await passwords.line.run(passwords.matches, current, tried.password_hash or passwords.nobodys())
            if not right or not tried.password_hash:
                visit.log(403, tried.refused)
                return await show(visit, WRONG, 403)
            await database.run(signin.was_right, tried)
            await database.run(people.choose_password, visit.session, tried.password_hash,
                               await passwords.line.run(passwords.hashed, new))
    except Busy:
        visit.log(503, "the waiting line is full")
        return await show(visit, BUSY, 503)
    except people.Refused as e:
        return await show(visit, str(e), 400)
    if visit.session.must_choose:
        return browser.to(browser.safe_next(visit.form.get("next")))
    return await show(visit, changed=True)
