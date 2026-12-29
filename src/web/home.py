"""The first page: who you are, what your role allows, how to connect an assistant."""


async def show(visit):
    return visit.render("home.html")
