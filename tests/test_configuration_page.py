"""The Configuration page's own sections (src/dashboard/views/configuration.py): the default perspective, brand notes,
site types and page words with their preview, and the files. The writes' rules: tests/test_config_tables.py."""
import builders
import pytest
import streamlit as st

import config
from operations import setup
from storage import config_tables as ct
from storage import db

GUIDE = "travelblog.example/x"


@pytest.fixture
def con(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DB_PATH", tmp_path / "t.db")
    monkeypatch.delenv("admin_password", raising=False)
    c = db.connect()
    db.seed(c)
    page = builders.page(c, GUIDE, "# A guide\n\nPlenty of choice.")
    answer = builders.answer(c, builders.collection(c))
    builders.source(c, answer, page)
    ct.save_label(c, "Tester", "travelblog.example", "blog")
    builders.light_again(c)
    c.commit()
    yield c
    c.close()


def page(section):
    from streamlit.testing.v1 import AppTest
    st.cache_data.clear()

    def script():
        from dashboard.views import configuration
        configuration.render()
    at = AppTest.from_function(script, default_timeout=60)
    at.session_state["cfg_section"] = section
    at.session_state["editor"] = "Sam"
    at.run()
    assert not at.exception, at.exception
    return at


def said(at):
    return "\n".join(e.value for e in [*at.markdown, *at.caption, *at.error, *at.success])


def button(at, label):
    return next(b for b in at.button if b.label == label)


def logged(con):
    return [tuple(r) for r in con.execute("SELECT editor, table_name, key FROM config_changes WHERE editor = 'Sam'")]


def test_the_default_perspective_and_a_note_are_saved(con):
    at = page("Brands")
    box = next(s for s in at.selectbox if s.label == "Default perspective")
    box.select("River Cabins")
    button(at, "Save").click().run()                       # the form's: the first on the page
    assert ct.default_perspective(con) == "River Cabins"
    at.selectbox(key="cfg_brand").select("Rosewood Gardens").run()
    at.text_input(key="cfg_b_note_Rosewood Gardens").input("Opened in 1931").run()
    at.button(key="cfg_b_save").click().run()
    assert ct.brand_notes(con) == {"Rosewood Gardens": "Opened in 1931"} and not at.exception
    assert logged(con) == [("Sam", "settings", "perspective"), ("Sam", "brands", "Rosewood Gardens")]


def test_a_role_is_saved_once_its_effect_was_shown(con):
    at = page("Site types")
    at.selectbox(key="cfg_t_type").select("blog").run()
    at.selectbox(key="cfg_t_role_blog").select("forum").run()
    assert at.button(key="cfg_t_save").disabled
    at.button(key="cfg_effect_types").click().run()
    assert "**1 stored listings** of 1 pages in 1 answers would be read otherwise: other → thread (1)" in said(at)
    assert ct.site_types(con)["blog"]["role"] is None                         # shown, nothing written
    at.button(key="cfg_t_save").click().run()
    assert ct.site_types(con)["blog"] == {"group": "editorial", "role": "forum"} and not at.exception
    assert con.execute("SELECT page_type FROM source_light").fetchone()[0] == "other"      # the past stays
    assert "1 past answer was read with earlier settings" in said(at)


def test_a_used_type_is_not_deleted_and_a_group_needs_no_preview(con):
    at = page("Site types")
    at.selectbox(key="cfg_t_type").select("blog").run()
    at.button(key="cfg_t_delete").click().run()
    assert "the type 'blog': give them another first" in said(at)
    at.text_input(key="cfg_t_group_blog").input("diaries").run()
    at.button(key="cfg_t_save").click().run()
    assert ct.site_types(con)["blog"] == {"group": "diaries", "role": None} and not at.exception


def test_page_words_are_saved_once_their_effect_was_shown(con):
    at = page("Site types")
    at.text_area(key="cfg_w_product_paths").input("tour\nx").run()
    assert not any(b.key == "cfg_w_save" for b in at.button)
    at.button(key="cfg_effect_words").click().run()
    assert "other → product (1)" in said(at)
    at.button(key="cfg_w_save").click().run()
    assert ct.page_words(con)["product_paths"] == ["tour", "x"] and not at.exception
    at.text_area(key="cfg_w_product_paths").input("Bad Word").run()
    assert "is not a word of an address" in said(at)


def test_the_preview_reads_the_headings_only_where_the_type_hangs_on_them(con):
    """A page whose headings name three brands is a listing whatever the words."""
    listing = builders.page(con, "guide.example/z", "# Orchard Hall\n\na\n\n# Rosewood Gardens\n\nb\n\n# River Cabins\n\nc")
    builders.source(con, con.execute("SELECT id FROM answers").fetchone()[0], listing)
    builders.light_again(con)
    roles, words = ct.light_tables(con)[2:]
    assert setup.read_otherwise(con, roles, words)["listings"] == 0
    changed = {**words, "product_paths": [*words["product_paths"], "z"]}
    assert setup.read_otherwise(con, roles, changed) == {"listings": 1, "pages": 1, "answers": 1,
                                                         "changes": [("listing → product", 1)]}


def test_the_files_say_where_they_differ(con):
    at = page("Files")
    shown = at.dataframe[0].value
    assert shown.values.tolist() == [["only in the database", "domain label travelblog.example"],
                                     ["only in the database", "main analysis"]]
