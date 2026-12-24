"""What a parser returns for one reply, whatever the provider: an Answer holding typed objects. extraction/store.py
writes what is here and nothing else. Each object is defined in docs/database.md ("Concepts")."""
from dataclasses import dataclass, field

CITED, LISTED = "cited", "listed"      # sources.role; None = the reply doesn't tell
OBJECTS = (CITED, LISTED, "organic")   # what a parser declares in COVERS, and Answer.not_told names


@dataclass
class Source:
    """One use of a page, as the reply gives it; the store merges those of one page. A cited page is `marked` (a source
    mark in the text), `linked` (a link in the text) or both; both None when the provider says cited but not how."""
    url: str
    role: str | None
    marked: bool | None = None
    linked: bool | None = None
    title: str = ""
    source_name: str = ""
    description: str = ""
    page_quotes: list[str] = field(default_factory=list)     # passages of the page the engine pointed at
    answer_quotes: list[str] = field(default_factory=list)   # answer text the page backs


@dataclass
class Organic:
    """One Google organic result, in Google's order."""
    url: str
    title: str
    domain: str


@dataclass
class Answer:
    """One reply. `sources` are in order of appearance; `not_told`: the OBJECTS this reply couldn't tell, so that "none"
    and "not told" stay apart."""
    answer_md: str
    answer_text: str
    model: str | None = None
    sources: list[Source] = field(default_factory=list)
    organic: list[Organic] = field(default_factory=list)
    not_told: list[str] = field(default_factory=list)

    @property
    def has_answer(self):
        return bool(self.answer_md.strip())
