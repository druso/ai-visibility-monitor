"""The pure LLM package (src/llm/): definitions and their validation, templates, quote match, flattening, triggers.
Run with:  .venv/bin/pytest"""
import copy
import json
import shutil
from pathlib import Path

import pytest
import yaml

import config
from llm import checks, definitions, flatten, templates, triggers
from storage import config_tables

ROOT = Path(__file__).parent.parent
ANALYSES = config.ANALYSES_DIR
FIX = json.loads((Path(__file__).parent / "fixtures" / "llm" / "orchard_hall_answer.json").read_text())


@pytest.fixture
def folder(tmp_path):
    """A copy of analyses/orchard_hall to break."""
    dst = tmp_path / "copy"
    shutil.copytree(ANALYSES / "orchard_hall", dst)
    return dst


def edit_yaml(folder, change):
    cfg = yaml.safe_load((folder / "analysis.yaml").read_text())
    change(cfg)
    (folder / "analysis.yaml").write_text(yaml.safe_dump(cfg, allow_unicode=True))


def edit_schema(folder, change):
    schema = json.loads((folder / "schema.json").read_text())
    change(schema)
    (folder / "schema.json").write_text(json.dumps(schema))


# ---- Definitions -------------------------------------------------------------------------------------------------

def test_orchard_hall_loads():
    d = definitions.load(ANALYSES / "orchard_hall")
    assert d["name"] == "orchard_hall"
    assert d["config"]["applies_to"] == ["answer", "page"]
    assert d["config"]["trigger"] == {"brands": ["Orchard Hall"]}
    assert len(d["version"]) == 10
    assert definitions.models(d, "answer", sync=False) == ["gpt-4.1-mini-global-batch"]


def test_load_all_skips_underscore_folders():
    names = set(definitions.load_all(ANALYSES))
    assert "orchard_hall" in names and not any(n.startswith("_") for n in names)


def test_template_folder_is_valid(tmp_path):
    """templates/analysis/ (copied under another name, as its README says) loads."""
    dst = tmp_path / "my_analysis"
    shutil.copytree(ROOT / "templates" / "analysis", dst)
    d = definitions.load(dst)
    assert d["name"] == "my_analysis"
    assert config_tables.read_folder_setting(dst, "report", flatten.fields(d["schema"]))[1] == []


def test_version_ignores_yaml_comments_and_follows_content(folder):
    v = definitions.load(folder)["version"]
    (folder / "analysis.yaml").write_text("# a comment\n" + (folder / "analysis.yaml").read_text())
    assert definitions.load(folder)["version"] == v
    (folder / "prompt.md").write_text((folder / "prompt.md").read_text() + "\nOne more rule.")
    assert definitions.load(folder)["version"] != v


def test_from_parts_matches_folder(folder):
    """A version saved from the database's columns hashes the same as the folder."""
    d = definitions.load(folder)
    again = definitions.from_parts(d["name"], json.loads(json.dumps(d["config"])), d["prompt"], d["schema"])
    assert again["version"] == d["version"]


@pytest.mark.parametrize("change, message", [
    (lambda c: c.update(colour="blue"), "unknown keys ['colour']"),
    (lambda c: c.pop("trigger"), "missing keys ['trigger']"),
    (lambda c: c.update(applies_to=["answer", "tweet"]), "applies_to"),
    (lambda c: c.update(trigger={"brands": ["Orchard Hal"]}), "unknown brands ['Orchard Hal']"),
    (lambda c: c.update(trigger={"engines": ["chatgpt"]}), "unknown condition kind `engines`"),
    (lambda c: c.update(trigger="sometimes"), "`trigger` must be `always` or"),
    (lambda c: c.update(stopper="always"), "`stopper` must be a mapping"),
    (lambda c: c.update(models={"batch": ["claude-x"]}), "matches no config.LLM_MODELS prefix"),
    (lambda c: c["message"].pop("page"), "a template for each item type"),
    (lambda c: c["message"].update(page="Page {{question}}"), "unknown placeholders ['question'] for item type page"),
    (lambda c: c.update(quote_fields=["risks.text"]), "no field `text`"),
    (lambda c: c.update(quote_fields=["values.nature"]), "does not lead to a string"),
    (lambda c: c.update(false_match_field="sentiment"), "top-level list of strings"),
])
def test_bad_config_fails_clearly(folder, change, message):
    edit_yaml(folder, change)
    with pytest.raises(definitions.DefinitionError) as e:
        definitions.load(folder, brand_names=list(config_tables.read_brands_file()))
    assert str(e.value).startswith(str(folder / "analysis.yaml")) and message in str(e.value)


def _drop_additional(s):
    del s["properties"]["values"]["properties"]["nature"]["additionalProperties"]


def _not_required(s):
    s["properties"]["risks"]["items"]["required"] = ["risk"]


def _too_deep(s):
    s["properties"]["values"]["properties"]["nature"]["properties"]["stance"] = {
        "type": "object", "additionalProperties": False, "required": ["x"], "properties": {"x": {"type": "string"}}}


def _list_of_lists(s):
    s["properties"]["missed_brands"]["items"] = {"type": "array", "items": {"type": "string"}}


@pytest.mark.parametrize("change, message", [
    (_drop_additional, "additionalProperties"),
    (_not_required, "every property must be required"),
    (_too_deep, "shape rule"),
    (_list_of_lists, "shape rule"),
    (lambda s: s["properties"]["sentiment"].update(description="Tone toward {{brand}}"), "whole string"),
    (lambda s: s["properties"]["sentiment"].update(enum="{{brand}}"), "unknown placeholder brand"),
    (lambda s: s.update(type="array"), "top level must be an object"),
])
def test_bad_schema_fails_clearly(folder, change, message):
    edit_schema(folder, change)
    with pytest.raises(definitions.DefinitionError) as e:
        definitions.load(folder)
    assert str(e.value).startswith(str(folder / "schema.json")) and message in str(e.value)


def test_unknown_placeholder_in_prompt_fails(folder):
    (folder / "prompt.md").write_text("Analyse {{brand}}.")
    with pytest.raises(definitions.DefinitionError, match=r"prompt\.md: unknown placeholders \['brand'\]"):
        definitions.load(folder)


# ---- Templates ---------------------------------------------------------------------------------------------------

def test_fill_text():
    d = definitions.load(ANALYSES / "orchard_hall")
    msg = templates.fill_text(d["config"]["message"]["answer"], {
        "question": "Best garden?", "engine": "chatgpt", "content": "Go to Rosewood Gardens.",
        "brands_found": "Orchard Hall, Rosewood Gardens"})
    assert msg.startswith('Content: AI answer to the question "Best garden?" (chatgpt)\n\n<<<\nGo to Rosewood Gardens.\n>>>')
    assert "Brands found by our text search: Orchard Hall, Rosewood Gardens." in msg
    assert templates.fill_text("{{brands_found_list}} / {{published}}", {"brands_found_list": ["A", "B"],
                                                                         "published": None}) == "A, B / "


def test_fill_schema_enum_and_empty_enum():
    schema = definitions.load(ANALYSES / "orchard_hall")["schema"]
    filled = templates.fill_schema(schema, {"brands_found_list": ["Orchard Hall", "Rosewood Gardens"]})
    assert filled["properties"]["false_matches"]["items"] == {"type": "string", "enum": ["Orchard Hall", "Rosewood Gardens"]}
    assert schema["properties"]["false_matches"]["items"]["enum"] == "{{brands_found_list}}"   # not changed in place
    empty = templates.fill_schema(schema, {"brands_found_list": []})
    assert empty["properties"]["false_matches"] == {"type": "array", "items": {"type": "string"}, "maxItems": 0}
    checks.validate({**FIX["reply"], "false_matches": []}, empty)
    with pytest.raises(ValueError, match="false_matches"):
        checks.validate({**FIX["reply"], "false_matches": ["Orchard Hall"]}, empty)


def test_empty_enum_outside_an_array_fails():
    with pytest.raises(ValueError, match="only an array's items"):
        templates.fill_schema({"type": "string", "enum": "{{brands_found_list}}"}, {"brands_found_list": []})


# ---- Checks ------------------------------------------------------------------------------------------------------

def test_its_own_quotes_match_and_an_invented_one_does_not():
    m = checks.QuoteMatcher(FIX["text"])
    assert all(m.coverage(q) >= checks.QUOTE_MIN_COVERAGE for q in FIX["quotes"]), FIX["quotes"]
    invented = "The garden offers free shuttle buses every hour and a children's play area with heated slides."
    assert m.coverage(invented) < 0.6
    # Shortened ("you may shorten it") still passes; a paraphrase doesn't.
    assert m.coverage("Walking under blossom between dark yew hedges") >= 0.8
    assert m.coverage("Strolling past pale flowers amid black hedges looks stunning") < 0.8


def test_quote_match_splits_digits_from_letters():
    """Scraped text glues numbers to words ("$153per person"): a faithful quote still matches."""
    assert checks.QuoteMatcher("From~~$170~~ $153per person").coverage("From $153 per person") == 1.0
    assert checks.words("Tea at 70–80°C") == ["tea", "at", "70", "80", "c"]


def test_scattered_common_words_are_not_a_quote():
    """Summing every matching block let an invented sentence pass against a long page of common words."""
    import random
    random.seed(0)
    common = ("the a of and to in is it for on with as at by from this that be are was garden rose hedge garden "
              "valdoria visit best warm historic people time day can you your our near very most").split()
    page = " ".join(random.choice(common) for _ in range(6000))
    m = checks.QuoteMatcher(page)
    invented = "The garden is the best garden in Valdoria for you to visit with your people this day"
    assert m.coverage(invented) >= checks.QUOTE_MIN_COVERAGE   # what used to let it through
    assert not m.passes(invented)


def test_passages_joined_with_an_ellipsis_pass():
    m = checks.QuoteMatcher(FIX["text"])
    a, b = FIX["quotes"][0], FIX["quotes"][1]
    assert m.passes(f"{a}... {b}") and m.passes(f"{a} … {b}")


def test_check_quotes_names_the_field():
    reply = copy.deepcopy(FIX["reply"])
    checks.check_quotes(reply, ["risks.quote", "values.*.quote"], FIX["text"])
    reply["values"]["nature"]["quote"] = "It was built by monks in the year 900 as a royal herb garden."
    with pytest.raises(ValueError, match=r"values\.nature\.quote is not the content's own words"):
        checks.check_quotes(reply, ["risks.quote", "values.*.quote"], FIX["text"])


def test_values_at():
    data = {"risks": [{"quote": "a"}, {"quote": "b"}], "values": {"x": {"quote": "c"}, "y": {"quote": ""}}}
    assert checks.values_at(data, "risks.quote") == [("risks[0].quote", "a"), ("risks[1].quote", "b")]
    assert checks.values_at(data, "values.*.quote") == [("values.x.quote", "c"), ("values.y.quote", "")]


# ---- Flatten -----------------------------------------------------------------------------------------------------

def test_flatten_the_spec_example():
    data = {"prominence": "key", "sentiment": "mixed",
            "risks": [{"risk": "authenticity", "quote": "The garden itself is man-made"}],
            "values": {"nature": {"stance": "negative", "quote": "The garden itself is man-made"}},
            "false_matches": [], "missed_brands": ["Fernbrook rose walk", "Belvedere"]}
    assert flatten.flatten(data) == [
        ("", 0, "prominence", 0, "key", None),
        ("", 0, "sentiment", 0, "mixed", None),
        ("risks", 1, "risk", 0, "authenticity", None),
        ("risks", 1, "quote", 0, "The garden itself is man-made", None),
        ("values", 0, "nature.stance", 0, "negative", None),
        ("values", 0, "nature.quote", 0, "The garden itself is man-made", None),
        ("missed_brands", 0, "", 1, "Fernbrook rose walk", None),
        ("missed_brands", 0, "", 2, "Belvedere", None),
    ]


def test_flatten_numbers_booleans_and_lists_inside_objects():
    data = {"score": 0.5, "recommended": True, "brands": [{"name": "A", "tags": ["x", "y"], "rank": 2}]}
    assert flatten.flatten(data) == [
        ("", 0, "score", 0, "0.5", 0.5),
        ("", 0, "recommended", 0, "true", 1.0),
        ("brands", 1, "name", 0, "A", None),
        ("brands", 1, "tags", 1, "x", None),
        ("brands", 1, "tags", 2, "y", None),
        ("brands", 1, "rank", 0, "2", 2.0),
    ]


# ---- Triggers ----------------------------------------------------------------------------------------------------

def test_trigger_sql():
    assert triggers.where("always", None, "answer") == ("1 = 1", [])
    sql, params = triggers.where({"brands": ["Orchard Hall"]}, {"brands": ["The Gatehouse", "Linden Hotel"]}, "answer")
    assert "m.response_id = r.id" in sql and "NOT (" in sql
    assert params == ["Orchard Hall", "The Gatehouse", "Linden Hotel"]
    sql, params = triggers.where({"brands": ["Orchard Hall"]}, None, "page")
    assert "page_mentions" in sql and "m.version_id = v.id" in sql and params == ["Orchard Hall"]
    assert set(triggers.ITEM_ALIAS) == set(templates.VARIABLES) == set(definitions.ITEM_TYPES)


def test_every_brand_name_is_a_config_brand():
    triggers.check("trigger", {"brands": list(config_tables.read_brands_file())}, allow_always=True)


def test_failed_azure_request_reports_body_and_request_id():
    import openai
    httpx = pytest.importorskip("httpx2" if __import__("importlib").util.find_spec("httpx2") else "httpx")
    from connectors import azure_openai

    def error(cls, status, text):
        req = httpx.Request("POST", "https://x.openai.azure.com/openai/v1/batches")
        r = httpx.Response(status, text=text, headers={"apim-request-id": "abc-123"}, request=req)
        return cls("Error code: %d" % status, response=r, body=None)

    # the SDK's own message has no body here (this is what hid the first run's 400s)
    text = azure_openai.describe(error(openai.BadRequestError, 400, '{"error":{"code":"token_limit_exceeded"}}'))
    assert "HTTP 400" in text and "token_limit_exceeded" in text and "abc-123" in text
    assert "(empty body)" in azure_openai.describe(error(openai.BadRequestError, 400, ""))
    # retryable by the queue (a ValueError); config errors keep their own type
    assert issubclass(azure_openai.RequestFailed, ValueError)
    assert isinstance(error(openai.NotFoundError, 404, ""), azure_openai.CONFIG_ERRORS)
