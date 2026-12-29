"""Configuration: brands (patterns tested before saving, candidates from the analyses), prompts, LLM analyses (switches,
the definition, report settings and explanations), domain labels, site types and page words, action settings, schedule,
annotations, the configuration as files and the change log. Reads in operations/setup.py; every write through
storage/config_tables.py (logged), after the editor unlocks editing (common.editor_form: a name, and admin_password when
set)."""
import io
import json
import zipfile
from datetime import date

import pandas as pd
import streamlit as st
import yaml

import config
from dashboard.views import common as c
from figures import basis, definitions
from llm import definitions as llm_definitions
from llm import flatten
from operations import setup as qc
from operations import status as ops
from storage import config_exchange, config_tables, db, redo_requests
from storage import schedule as rhythm

SECTIONS = ["Brands", "Prompts", "Analyses", "Domain labels", "Site types", "Actions", "Schedule", "Annotations",
            "Files", "Change log"]
NEW = "+ new brand"


def _fresh(fn, *args, **kw):
    """Uncached: this page shows what was just saved."""
    con = db.connect()
    try:
        return fn(con, *args, **kw)
    finally:
        con.close()


def _write(fn, *args, **kw):
    """Run a config_tables write as the editor; a refused write shows its reason. Clears the cached reads and reruns
    with a confirmation. Returns False when refused."""
    con = db.connect()
    try:
        out = fn(con, st.session_state["editor"], *args, **kw)
    except (config_tables.ConfigError, llm_definitions.DefinitionError) as e:
        st.error(str(e))
        return False
    finally:
        con.close()
    st.cache_data.clear()
    st.session_state["cfg_saved"] = "Saved (any change is logged: Change log)."
    st.rerun()
    return out


def _past_said():
    """What a button about the past did or why it did nothing (_ask_light(), _ask_llm())."""
    if "cfg_past" in st.session_state:
        kind, text = st.session_state.pop("cfg_past")
        (st.success if kind == "success" else st.error)(text)


def _past_light(editor):
    """What an edit of the brands, labels, site types or page words changes: the answers read from now on, and past ones once asked for."""
    _past_said()
    n = _fresh(qc.earlier_settings)["answers"]
    st.caption("Applies to new answers." + (f" {n:,} past answer{'s were' if n > 1 else ' was'} read with earlier "
                                            "settings." if n else ""))
    if not (editor and n):
        return
    if _fresh(redo_requests.next_one, ("light",)):
        return st.caption("They have been asked to be read again: the next ticks do it (Pipeline).")
    with st.expander("Apply to the past"):
        since = st.date_input("Answers from", value=None, key="cfg_past_from", help="Empty: every past answer.")
        since = since and since.isoformat()
        p = _fresh(qc.earlier_settings, since)
        changed = ", ".join(p["settings"][:10]) + (" …" if len(p["settings"]) > 10 else "")
        st.caption(f"{p['answers']:,} answers and the {p['texts']:,} page texts they were read with, which other "
                   "answers may share, are read again with today's settings"
                   + (f" (changed since: {changed})" if changed else "") + ". That spends nothing. LLM analyses that it "
                   "brings, also those never made for these answers (of an analysis switched on since), wait for an OK "
                   "on the Pipeline page.")
        st.button("Apply to the past", key="cfg_past_light", icon=":material/history:", disabled=not p["answers"],
                  on_click=_ask_light, args=(editor, since, p))


def _ask_light(editor, since, shown):
    """The click, with what was shown when the button was drawn."""
    if _fresh(redo_requests.next_one, ("light",)):
        st.session_state["cfg_past"] = ("error", "Someone has asked for this already. Nothing was asked again.")
    elif _fresh(qc.earlier_settings, since) != shown:
        st.session_state["cfg_past"] = ("error", "What it would read again has changed since it was shown: look at it "
                                                 "again. Nothing was asked.")
    else:
        _fresh(redo_requests.ask, editor, "light", redo_requests.scope(since))
        st.cache_data.clear()
        st.session_state["cfg_past"] = ("success", "Asked: the next tick reads them again, also while the pipeline is "
                                                   "paused.")


def _past_analyses(name, editor):
    """A request to have past records analysed in a version. What it would run is worked out when asked for, and what
    was shown is what is agreed to."""
    st.subheader("Past answers and pages")
    _past_said()
    st.caption("A version is for what is collected from the day it became current. Past records get it, and what is "
               "missing, failed or out of step is made again, only when asked for here.")
    versions = dict(_fresh(qc.versions, name))
    p = _fresh(qc.prompts)
    label = dict(zip(p["id"], [f"#{n} {t}" for n, t in zip(p["number"], p["text"])]))
    cols = st.columns(3)
    version = cols[0].selectbox("Version", list(versions), key=f"cfg_past_version_{name}",
                                format_func=lambda v: f"{v} (current since {versions[v]})")
    since, until = (cols[i].date_input(text, value=None, key=f"cfg_past_{text}_{name}", help="Empty: no limit.")
                    for i, text in ((1, "Answers from"), (2, "Answers to")))
    chosen = st.multiselect("Of these prompts", list(label), format_func=label.get, key=f"cfg_past_prompts_{name}",
                            placeholder="Those it is switched on for")
    try:
        about = redo_requests.scope(since and since.isoformat(), until and until.isoformat(), chosen or None)
    except config_tables.ConfigError as e:
        return st.error(str(e))
    wanted = (name, version, about)
    st.button("Preview", key="cfg_past_preview", icon=":material/calculate:", on_click=_preview_llm, args=(wanted,))
    of, r = st.session_state.get("cfg_past_previewed", (None, None))
    if of != wanted:
        return
    if not r["records"]:
        return st.caption("Nothing to analyse: every record it is for has this version's output, or it is under way.")
    n, cost = redo_requests.analyses(r["records"]), redo_requests.money(r["cost"], r["about"])
    reasons = ", ".join(f"{k} {reason}" for reason, k in r["reasons"].items())
    left = "" if r["left"] is None else f"; ${r['left']:.2f} left of this month's limit"
    st.markdown(f"**{n}** ({reasons}), estimated cost **{cost}**{left}.")
    st.button(f"Run {n} ({cost})", key="cfg_past_llm", disabled=not editor, icon=":material/history:",
              on_click=_ask_llm, args=(editor, wanted, r))


def _preview_llm(wanted):
    st.session_state["cfg_past_previewed"] = (wanted, _fresh(redo_requests.llm_preview, *wanted))


def _ask_llm(editor, wanted, shown):
    """The click, with the preview the button was drawn with; refused, the preview is made again."""
    name, version, about = wanted
    try:
        _fresh(redo_requests.ask, editor, "llm", about, name, version, shown["records"], shown["cost"])
    except config_tables.ConfigError as e:
        st.session_state["cfg_past"] = ("error", f"{str(e)[0].upper()}{str(e)[1:]}.")
        return _preview_llm(wanted)
    del st.session_state["cfg_past_previewed"]
    st.session_state["cfg_past"] = ("success", "Approved: the ticks of a running pipeline run it, after what new "
                                               "collections need.")


def _initial(key, **default):
    """A widget's initial value, unless its session state was set (a prefill): passing both makes Streamlit warn."""
    return {} if key in st.session_state else default


def _py(v):
    """numpy and pandas scalars as plain Python (the database drivers take only these)."""
    if v is None or (not isinstance(v, str) and pd.isna(v)):
        return None
    return v.item() if hasattr(v, "item") else v


# ---- Brands ---------------------------------------------------------------------------------------------------------

def _default_perspective(editor):
    """Which brand the dashboard and the MCP server open on."""
    options = [None, *(b["name"] for b in _fresh(config_tables.brands) if b["kind"] in config_tables.OWN_KINDS)]
    try:
        current = _fresh(config_tables.default_perspective)
    except config_tables.ConfigError as e:
        st.error(str(e), icon=":material/error:")
        current = None
    with st.form("cfg_perspective"):
        st.markdown("**Default perspective**: whose figures the dashboard and the MCP server open on; readers can "
                    "switch. It follows a rename, and that brand can't be deleted or made a competitor.")
        chosen = st.selectbox("Default perspective", options, index=options.index(current), label_visibility="collapsed",
                              format_func=lambda b: b or basis.US)
        if st.form_submit_button("Save", disabled=not editor) and chosen != current:
            _write(config_tables.save_perspective, chosen)


def brands(editor):
    df = _fresh(qc.brands)
    st.markdown("The brands our text search finds in answers and cited pages. Patterns are regular expressions, "
                "case-insensitive (`(?-i:…)` makes a part case-sensitive, e.g. `(?-i:\\bMoss\\b)`).")
    df["note"] = df["name"].map(_fresh(config_tables.brand_notes))
    st.dataframe(df.assign(patterns=df["patterns"].str.replace("\n", "  ·  ")), hide_index=True, width="stretch",
                 column_config={"patterns": st.column_config.TextColumn(width="large"),
                                "answers": st.column_config.NumberColumn(help="Answers naming it, all time"),
                                "pages": st.column_config.NumberColumn(help="Cited page versions naming it"),
                                "analyses": st.column_config.TextColumn(
                                    help="Analyses naming it: rename or delete it there first")})
    _default_perspective(editor)
    if not editor:
        return
    st.subheader("Add or change a brand")
    names, notes = df["name"].tolist(), _fresh(config_tables.brand_notes)
    sel = st.selectbox("Brand", [NEW, *names], key="cfg_brand")
    row = df[df["name"] == sel].iloc[0] if sel != NEW else None
    k = "new" if row is None else sel
    cols = st.columns([2, 1])
    name = cols[0].text_input("Name", key=f"cfg_b_name_{k}",
                              **_initial(f"cfg_b_name_{k}", value=row["name"] if row is not None else ""))
    kind = cols[1].selectbox("Kind", config_tables.KINDS, key=f"cfg_b_kind_{k}",
                             **_initial(f"cfg_b_kind_{k}",
                                        index=config_tables.KINDS.index(row["kind"]) if row is not None else 2),
                             help="own: our main brand; own_property: another brand of ours (counted as us); "
                                  "competitor")
    text = st.text_area("Patterns, one per line", key=f"cfg_b_pat_{k}", height=120,
                        **_initial(f"cfg_b_pat_{k}", value=row["patterns"] if row is not None else ""))
    patterns = [p.strip() for p in text.splitlines() if p.strip()]
    note = st.text_input("Note", key=f"cfg_b_note_{k}", help="For whoever edits this: nothing reads it.",
                         **_initial(f"cfg_b_note_{k}", value=notes.get(sel, "")))
    b1, b2, b3 = st.columns(3)
    if b1.button("Test on stored answers and pages", icon=":material/science:", key="cfg_b_test"):
        try:
            st.session_state["cfg_b_result"] = (k, _fresh(qc.test_patterns, patterns, None if row is None else sel))
        except config_tables.ConfigError as e:
            st.error(str(e))
    if b2.button("Save", type="primary", icon=":material/save:", key="cfg_b_save"):
        _write(config_tables.save_brand, name, kind, patterns, old_name=None if row is None else sel, note=note)
    if row is not None:
        sure = b3.checkbox("Delete this brand", key=f"cfg_b_del_{k}")
        if sure and b3.button("Confirm delete", icon=":material/delete:", key="cfg_b_delete"):
            _write(config_tables.delete_brand, sel)
    _past_light(editor)
    result = st.session_state.get("cfg_b_result")
    if result and result[0] == k:
        r = result[1]
        before = r["before"]
        st.markdown(f"Searched the latest **{r['answers']} answers** and **{r['pages']} pages**: the patterns match "
                    f"**{r['matched']['answer']} answers** and **{r['matched']['page']} pages**"
                    + (f" (now {before['answer']} and {before['page']})." if before else "."))
        if len(r["rows"]):
            st.dataframe(r["rows"], hide_index=True, width="stretch",
                         column_config={"snippet": st.column_config.TextColumn(width="large")})
        elif before:
            st.caption("No text changes match.")

    st.subheader("Brand candidates")
    st.caption("Names the main LLM analysis lists as brands our text search missed, minus those a tracked brand's "
               "patterns already match. Select one to start a new brand with it.")
    if off := c.q(qc.candidates_off):
        st.caption(off)
        return
    cand = c.q(qc.candidates)
    if cand.empty:
        st.caption("None yet.")
        return
    event = st.dataframe(cand, hide_index=True, width="stretch", on_select="rerun", selection_mode="single-row",
                         key="cfg_cand")
    rows = event.selection.rows if event and event.selection else []
    if rows and st.button(f"Start a brand named {cand.iloc[rows[0]]['name']}", icon=":material/add:"):
        n = cand.iloc[rows[0]]["name"]
        st.session_state.update({"cfg_brand": NEW, "cfg_b_name_new": n, "cfg_b_kind_new": "competitor",
                                 "cfg_b_pat_new": qc.suggest_pattern(n)})
        st.rerun()


# ---- Prompts --------------------------------------------------------------------------------------------------------

EDITABLE = ["group_code", "group_name", "intent", "weight", "active", "external_id"]


def prompts(editor):
    df = _fresh(qc.prompts)
    st.markdown("A prompt's text is never edited (a reworded prompt is a new row: its history would mix two "
                "questions). Switch one off instead; `branded` follows our brands' patterns as they are today.")
    show = df.assign(active=df["active"].astype(bool))
    cfg = {"id": None, "number": st.column_config.NumberColumn("#", width="small", disabled=True),
           "text": st.column_config.TextColumn(width="large", disabled=True),
           "branded": st.column_config.CheckboxColumn(disabled=True, help="Names one of our brands"),
           "analyses": st.column_config.TextColumn(disabled=True, help="Switch them in Analyses"),
           "weight": st.column_config.NumberColumn(min_value=0.1, step=0.1, help="Importance in the actions' score"),
           "active": st.column_config.CheckboxColumn(help="Asked in every collection"),
           "external_id": st.column_config.TextColumn("External id")}
    if not editor:
        st.dataframe(show, hide_index=True, width="stretch", column_config=cfg)
        return
    edited = st.data_editor(show, hide_index=True, width="stretch", column_config=cfg, key="cfg_prompts",
                            disabled=["number", "text", "branded", "analyses"])
    changes = []
    for (_, a), (_, b) in zip(show.iterrows(), edited.iterrows()):
        diff = {f: _py(b[f]) for f in EDITABLE if _py(a[f]) != _py(b[f])}
        if diff:
            if "active" in diff:
                diff["active"] = int(bool(diff["active"]))
            if "weight" in diff:
                diff["weight"] = float(diff["weight"])
            changes.append((int(a["id"]), diff))
    if changes:
        st.caption(f"{len(changes)} prompt{'s' if len(changes) > 1 else ''} changed: "
                   + "; ".join(f"#{df.loc[df['id'] == i, 'number'].iloc[0]} {', '.join(d)}" for i, d in changes))
        if st.button("Save the changes", type="primary", icon=":material/save:"):
            con = db.connect()
            try:
                for pid, diff in changes:
                    config_tables.update_prompt(con, editor, pid, **diff)
            except config_tables.ConfigError as e:
                st.error(str(e))
            else:
                st.cache_data.clear()
                st.session_state["cfg_saved"] = f"{len(changes)} prompts saved."
                st.rerun()
            finally:
                con.close()

    st.subheader("Add a prompt")
    groups = df.drop_duplicates("group_code").set_index("group_code")["group_name"].to_dict()
    with st.form("cfg_add_prompt", clear_on_submit=False):
        text = st.text_input("Text, as a customer would ask it")
        cols = st.columns([2, 1, 1])
        group = cols[0].selectbox("Group", [*groups, "+ new group"],
                                  format_func=lambda g: f"{g}. {groups[g]}" if g in groups else g)
        new_code = cols[1].text_input("New group code")
        new_name = cols[2].text_input("New group name")
        cols = st.columns([1, 1, 2])
        intent = cols[0].text_input("Intent (free label)")
        weight = cols[1].number_input("Weight", 0.1, 10.0, 1.0, 0.1)
        analyses = cols[2].multiselect("LLM analyses (from today)", _fresh(lambda con: [
            r[0] for r in con.execute("SELECT name FROM current_analyses ORDER BY name")]))
        if st.form_submit_button("Add", type="primary"):
            code, gname = (new_code.strip(), new_name.strip()) if group == "+ new group" else (group, groups[group])
            if not code:
                st.error("A new group needs a code.")
            else:
                _write(config_tables.add_prompt, text, code, gname, intent=intent or None, weight=weight,
                       analyses=analyses)
    st.caption("Asked from the next collection on. To compare with another tracking tool, add the same text there "
               "and paste its id as the external id.")


# ---- Analyses -------------------------------------------------------------------------------------------------------

def analyses(editor):
    names = _fresh(lambda con: [r[0] for r in con.execute(
        "SELECT name FROM current_analyses ORDER BY name")])
    if not names:
        st.info("No LLM analysis yet (a new analyses/<name>/ folder is read in at the next start or tick).")
        return
    main = _fresh(config_tables.main_analysis)
    with st.form("cfg_main_analysis"):
        st.markdown("**Main analysis**: the one Overview, Sources, Actions and the MCP server report, and whose "
                    "missed brands and false-match flags are read. Others show only in the selectors and on Compare "
                    "analyses.")
        chosen = st.selectbox("Main analysis", names, index=names.index(main) if main in names else 0,
                              label_visibility="collapsed")
        if st.form_submit_button("Save", disabled=not editor) and chosen != main:
            _write(config_tables.set_main_analysis, chosen)
    stored = _fresh(config_tables.setting, "main_analysis")
    if stored != main:
        st.warning(f"The setting names {stored!r}, which is no current analysis: {main!r} is read instead.")
    name = st.selectbox("Analysis", names, index=names.index(main) if main in names else 0, key="cfg_analysis",
                        format_func=lambda n: f"{n} (main)" if n == main else n)
    parts = _fresh(qc.analysis_parts, name)
    st.caption(f"Current version `{parts['version']}`. Its folder `analyses/{name}/` isn't read again: "
               "an edit is made here, or brought in with an import (Files).")
    p = _fresh(qc.prompts)
    label = dict(zip(p["id"], [f"#{n} {t}" for n, t in zip(p["number"], p["text"])]))

    st.subheader("Switched on for")
    on = _fresh(qc.switched_on, name)
    chosen = st.multiselect("Prompts", list(label), default=sorted(on), format_func=label.get, key=f"cfg_on_{name}",
                            disabled=not editor)
    st.caption("Forward only: a switch acts on what is collected from now on.")
    if editor and set(chosen) != on:
        add, drop = set(chosen) - on, on - set(chosen)
        st.caption(f"Switch on {len(add)}, off {len(drop)}.")
        if st.button("Save the switches", type="primary", key="cfg_switch"):
            con = db.connect()
            try:
                config_tables.switch_analysis(con, editor, name, sorted(add), True)
                config_tables.switch_analysis(con, editor, name, sorted(drop), False)
            finally:
                con.close()
            st.cache_data.clear()
            st.session_state["cfg_saved"] = "Switches saved."
            st.rerun()

    _past_analyses(name, editor)

    st.subheader("Report settings and explanations")
    st.caption("What the Perception page shows, what the action rules look for and where missed brands are listed "
               "(report), and what each field and value means (explain). Not part of the analysis's version: saving "
               "changes nothing already analysed.")
    for kind in ("report", "explain"):
        current = _fresh(config_tables.setting, f"{kind}.{name}") or {}
        text = st.text_area(f"{kind}.yaml", yaml.safe_dump(current, sort_keys=False, allow_unicode=True, width=110),
                            height=220 if kind == "report" else 360, key=f"cfg_{kind}_{name}", disabled=not editor)
        for w in config_tables.report_warnings(current) if kind == "report" else ():
            st.warning(w, icon=":material/warning:")
        if editor and st.button(f"Save {kind}", key=f"cfg_save_{kind}"):
            try:
                value = yaml.safe_load(text) or {}
            except (yaml.YAMLError, ValueError) as e:   # ValueError: an impossible date
                st.error(f"Not valid YAML: {e}")
            else:
                _write(config_tables.set_setting, f"{kind}.{name}", value,   # checked: report/explain_problems()
                       flatten.fields(json.loads(parts["schema"])))

    st.subheader("Definition")
    st.caption("Editing the analysis's configuration, prompt or schema makes a new version. What is collected "
               "from now on is analysed with it, a page cited again too; what was analysed before keeps its outputs. "
               "Validated before saving.")
    if not editor:
        with st.expander("analysis.yaml, prompt.md, schema.json"):
            st.code(parts["config"], language="yaml")
            st.code(parts["prompt"], language="markdown")
            st.code(parts["schema"], language="json")
        return
    with st.form(f"cfg_def_{name}"):
        cfg_text = st.text_area("analysis.yaml", parts["config"], height=300)
        prompt_text = st.text_area("prompt.md", parts["prompt"], height=300)
        schema_text = st.text_area("schema.json", parts["schema"], height=300)
        if st.form_submit_button("Validate and save as a new version", type="primary"):
            try:
                cfg, schema = yaml.safe_load(cfg_text), json.loads(schema_text)
            except (yaml.YAMLError, ValueError) as e:
                st.error(f"Not valid: {e}")
            else:
                brands_ = _fresh(config_tables.brand_names)
                try:
                    d = llm_definitions.from_parts(name, cfg, prompt_text, schema, brand_names=brands_)
                except llm_definitions.DefinitionError as e:
                    st.error(str(e))
                else:
                    if d["version"] == parts["version"]:
                        st.info("No change.")
                    else:
                        _write(config_tables.save_analysis, name, d["version"], cfg, prompt_text, schema)


# ---- Domain labels --------------------------------------------------------------------------------------------------

def labels(editor):
    st.markdown("What kind of site each domain is (and, for official and reseller sites, whose). Every tracked "
                "brand's own site needs a label, or the lookalike rule calls it a reseller.")
    if note := _fresh(config_tables.undeclared_note):
        st.warning(note)
    un = c.q(qc.unlabelled)
    st.markdown("**Most used unlabelled domains** (select one to label it)")
    event = st.dataframe(un, hide_index=True, width="stretch", on_select="rerun", selection_mode="single-row",
                         key="cfg_unlabelled", column_config={"example": st.column_config.LinkColumn(width="large")})
    rows = event.selection.rows if event and event.selection else []
    if rows and st.session_state.get("cfg_l_domain") != un.iloc[rows[0]]["domain"]:
        st.session_state["cfg_l_domain"] = un.iloc[rows[0]]["domain"]
    if editor:
        brand_names = _fresh(config_tables.brand_names)
        with st.form("cfg_label"):
            cols = st.columns([2, 1, 1, 2])
            domain = cols[0].text_input("Domain", key="cfg_l_domain")
            type_ = cols[1].selectbox("Type", _fresh(config_tables.site_types).of_labels(), help=definitions.tooltip("type_group"))
            brand = cols[2].selectbox("Brand", ["", *sorted(brand_names)],
                                      help="Official: its owner; reseller: the brand it resells. Else empty.")
            note = cols[3].text_input("Note")
            if st.form_submit_button("Save the label", type="primary"):
                _write(config_tables.save_label, domain, type_, brand or None, note or None)
        _past_light(editor)
    st.markdown("**Labels**")
    lab = c.q(qc.labels)
    find = st.text_input("Filter", key="cfg_l_find", placeholder="domain, type or brand")
    if find:
        lab = lab[lab.apply(lambda r: find.lower() in " ".join(str(v) for v in r.values).lower(), axis=1)]
    st.dataframe(lab, hide_index=True, width="stretch")
    if editor and len(lab):
        cols = st.columns([3, 1])
        gone = cols[0].selectbox("Delete a label", ["", *lab["domain"]], key="cfg_l_delete")
        if gone and cols[1].button("Delete", icon=":material/delete:"):
            _write(config_tables.delete_label, gone)


# ---- Site types and page words ----------------------------------------------------------------------------------------

NEW_TYPE = "+ new type"
WORDS_HELP = {"product_paths": "Words of an address that make a page a product page: garden-tools",
              "product_schemas": "schema.org types that do: Book",
              "listing_nouns": "What a ranking's title counts: “the 10 best …”",
              "listing_verbs": "What it tells the reader to do: “7 … to try”"}


def site_types(editor):
    types = _fresh(config_tables.site_types)
    used = _fresh(qc.labels_by_type)
    st.markdown("The types a domain label can have. The figures split third-party sites by their **group**, in the order "
                "below; a type's **role**, one of the core's, is what the rules act on: whose a site is, how its pages "
                "read, whether an action asks for it.")
    st.dataframe(pd.DataFrame([{"type": t, "group": d["group"], "role": d["role"], "labels": used.get(t, 0)}
                               for t, d in types.items()]), hide_index=True, width="stretch")
    declared = list(_fresh(config_tables.declared_types))
    if editor:
        _type_form(types, declared)
        _order_form(declared)
    st.subheader("Page words")
    st.markdown("The words of this industry that the rules for page types read, beside the core's own.")
    words = _fresh(config_tables.page_words)
    if not editor:
        st.dataframe(pd.DataFrame([{"list": k, "words": ", ".join(v)} for k, v in words.items()]), hide_index=True,
                     width="stretch")
        return
    cols = st.columns(2)
    new = {k: [w.strip() for w in cols[i % 2].text_area(
        k, "\n".join(v), key=f"cfg_w_{k}", help=WORDS_HELP[k] + ". One per line.").splitlines() if w.strip()]
        for i, (k, v) in enumerate(words.items())}
    if new != words:
        problems = config_tables.setting_problems("page_words", new)
        for p in problems:
            st.error(p)
        if not problems and _effect("words", _roles(types), new):
            if st.button("Save the words", type="primary", icon=":material/save:", key="cfg_w_save"):
                _write(config_tables.set_setting, "page_words", new)
    _past_light(editor)


def _roles(types):
    return {t: d["role"] for t, d in types.items()}


def _effect(what, roles, words):
    """Shows how many stored listings would be read otherwise, once asked for: whether it has been, for this draft."""
    draft = (what, json.dumps([roles, words], sort_keys=True))
    if st.button("Preview", icon=":material/calculate:", key=f"cfg_effect_{what}",
                 help="How many of the stored listings would be read otherwise. Needed before saving."):
        st.session_state["cfg_effect"] = (draft, _fresh(qc.read_otherwise, roles, words))
    of, n = st.session_state.get("cfg_effect", (None, None))
    if of != draft:
        return False
    if n["listings"]:
        st.markdown(f"**{n['listings']:,} stored listings** of {n['pages']:,} pages in {n['answers']:,} answers would be "
                    "read otherwise: " + ", ".join(f"{k} ({v:,})" for k, v in n["changes"][:6])
                    + (" …" if len(n["changes"]) > 6 else "") + ". Saving changes none of them: they follow once the past "
                    "is asked to be read again.")
    else:
        st.caption("No stored listing would be read otherwise.")
    return True


def _type_form(types, declared):
    st.subheader("Add or change a type")
    sel = st.selectbox("Type", [NEW_TYPE, *declared, *(r for r in config.ROLES[:-1] if r not in declared)],
                       key="cfg_t_type")
    was = types.get(sel, {"group": "", "role": None})
    cols = st.columns(3)
    name = cols[0].text_input("Name", "", key="cfg_t_name") if sel == NEW_TYPE else sel
    group = cols[1].text_input("Group", was["group"], key=f"cfg_t_group_{sel}")
    roles = [None, *config.ROLES[:-1]]
    role = cols[2].selectbox("Role", roles, index=roles.index(was["role"]), format_func=lambda r: r or "none",
                             key=f"cfg_t_role_{sel}", disabled=sel in config.ROLES)
    if sel != NEW_TYPE and (group, role) == (was["group"], was["role"]):
        ready = False
    elif role == was["role"] and sel != NEW_TYPE:
        st.caption("Another group moves its sites in the figures at once, those of the past too.")
        ready = True
    else:
        ready = _effect("types", {**_roles(types), name: role}, _fresh(config_tables.page_words))
    cols = st.columns(2)
    if cols[0].button("Save the type", type="primary", icon=":material/save:", key="cfg_t_save", disabled=not ready):
        if sel == NEW_TYPE and name in types:
            st.error(f"There is a type {name!r} already.")
        else:
            _write(config_tables.save_type, name, group, role)
    if sel != NEW_TYPE and sel not in config.ROLES and cols[1].button("Delete the type", icon=":material/delete:",
                                                                      key="cfg_t_delete"):
        _write(config_tables.delete_type, sel)


def _order_form(declared):
    if len(declared) < 2:
        return
    with st.form("cfg_t_order"):
        text = st.text_area("Order of the types, one per line: the figures show their groups in it",
                            "\n".join(declared), height=160)
        if st.form_submit_button("Save the order"):
            _write(config_tables.save_type_order, text.split())


# ---- Action settings ------------------------------------------------------------------------------------------------

def actions(editor):
    s = _fresh(config_tables.actions_settings)
    d = config_tables.ACTION_DEFAULTS
    st.markdown(definitions.TERMS["action_score"].short + " Thresholds and lever weights apply to the Actions page at "
                "once; values equal to the defaults are not stored.")
    with st.form("cfg_actions"):
        cols = st.columns(3)
        min_answers = cols[0].number_input("Min answers", 1, 50, int(s["min_answers"]),
                                           help="A page (or prompt) needs at least this many window answers")
        stale = cols[1].number_input("Stale after (months)", 1, 120, int(s["stale_months"]))
        top = cols[2].number_input("Organic top", 1, 100, int(s["organic_top"]), help="'Ranks' = in this top N")
        st.markdown("**Lever weights** (0 turns the rule off)")
        cols = st.columns(3)
        levers = {k: cols[i % 3].number_input(definitions.RULES[k].name, 0.0, 5.0, float(v), 0.1,
                                              help=definitions.RULES[k].short)
                  for i, (k, v) in enumerate(s["levers"].items())}
        if st.form_submit_button("Save", type="primary", disabled=not editor):
            new = {"min_answers": min_answers, "stale_months": stale, "organic_top": top, "levers": levers}
            value = {k: v for k, v in new.items() if k != "levers" and v != d[k]}
            if lv := {k: v for k, v in levers.items() if v != d["levers"][k]}:
                value["levers"] = lv
            _write(config_tables.set_setting, "actions", value)
    st.caption("What a rule looks for in the main LLM analysis (weak values, risks) is in the analysis's report "
               "settings: Analyses › Report settings and explanations.")
    if not editor:
        st.caption("Unlock editing above to change them.")


# ---- Schedule -------------------------------------------------------------------------------------------------------

def schedule(editor):
    stored = _fresh(config_tables.setting, "schedule")   # before the state: a change in between is then seen as one
    state = _fresh(ops.status)
    fields, drawn = {"cfg_every", "cfg_start"} <= st.session_state.keys(), st.session_state.get("cfg_schedule_from", "")
    if changed := drawn != stored or not fields:   # the first time, after a save, or stored by a tick or another editor
        st.session_state.update(cfg_schedule_from=stored, cfg_every=state["collect_every"],
                                cfg_start=(state["start"] or "")[:19].replace("T", " "))
        if fields and drawn != "":
            st.warning(rhythm.CHANGED)
    last, nxt = (rhythm.minute(state[k] or "none yet") for k in ("last_collection", "next_collection"))
    st.markdown(f"A collection (every active prompt on every engine, then the cited pages and the LLM analyses) "
                f"starts **{_fresh(rhythm.phrase)}**, on a fixed slot: current slot {last}, next {nxt} (UTC). Late ticks "
                "and collections by hand don't move it. The ticks themselves run every 15 minutes (Railway cron); start "
                "or pause the pipeline on the Pipeline page.")
    st.caption("Each collection spends on the providers (one request per prompt and engine) and on Azure for the "
               "analyses: a shorter interval multiplies both. The LLM tasks pause at Azure's monthly limit, if one is "
               "set (settings.yaml); what was spent is on the Pipeline page.")
    cols = st.columns(2)
    every = cols[0].text_input("Collect every", key="cfg_every",
                               help="A whole number of hours or days, at least 1 hour: 6 hours, 7 days")
    start = cols[1].text_input("Counting from (UTC)", key="cfg_start",
                               help="A date and time: 2027-01-04 17:45. Later than now, nothing opens before it. Not "
                                    "later than a provider's last scheduled collection, it changes nothing: that one "
                                    "is counted from. Empty: the next collection opens at once, and the following ones "
                                    "count from it.")
    try:
        new = rhythm.parse(every, start)
        st.markdown(f"With this, the next collection would open: **{rhythm.minute(_fresh(ops.next_collection, new))}**"
                    + ("" if state["enabled"] else ", once the pipeline is started") + ".")
    except config_tables.ConfigError as e:
        new = None
        st.error(str(e))
    if st.button("Save", type="primary", disabled=not (editor and new), key="cfg_schedule_save") and not changed:
        def save(con, by):
            rhythm.save_over(con, by, stored, every, start)
            st.session_state["cfg_schedule_from"] = ""   # what was saved is shown anew
        if _write(save) is False:   # changed just now
            st.rerun()
    if not editor:
        st.caption("Unlock editing above to change it.")


# ---- Annotations ----------------------------------------------------------------------------------------------------

def annotations(editor):
    st.markdown("Notes drawn on every trend chart (an engine change, a site launch, an outage). Analysis versions "
                "are drawn by themselves.")
    a = _fresh(qc.annotations)
    st.dataframe(a, hide_index=True, width="stretch") if len(a) else st.caption("No annotation yet.")
    if not editor:
        return
    with st.form("cfg_annotation"):
        cols = st.columns([1, 1, 3])
        when = cols[0].date_input("Date", value=date.today())
        engine = cols[1].selectbox("Engine", ["", *config.ENGINES], format_func=lambda e: e or "all engines")
        text = cols[2].text_input("Text")
        if st.form_submit_button("Add", type="primary"):
            _write(config_tables.add_annotation, when.isoformat(), text, engine or None)
    if len(a):
        cols = st.columns([3, 1])
        gone = cols[0].selectbox("Delete an annotation", [None, *a["id"]], key="cfg_a_delete",
                                 format_func=lambda i: "" if i is None else
                                 " · ".join(str(v) for v in a.loc[a["id"] == i, ["date", "text"]].iloc[0]))
        if gone is not None and cols[1].button("Delete", icon=":material/delete:", key="cfg_a_del"):
            _write(config_tables.delete_annotation, int(gone))


# ---- The configuration as files, and the change log ---------------------------------------------------------------------

def files(editor):
    st.markdown("This database holds the configuration. The files of the configuration folder are read into what a "
                "database doesn't have yet, and by an import (`src/configuration.py import`). Download them to commit "
                "what was changed here.")
    texts = _fresh(config_exchange.files)
    whole = io.BytesIO()
    with zipfile.ZipFile(whole, "w", zipfile.ZIP_DEFLATED) as z:
        for name, text in texts.items():
            z.writestr(name, text)
    st.download_button("The whole folder (zip)", whole.getvalue(), "config.zip", "application/zip", type="primary",
                       icon=":material/download:", key="cfg_zip")
    single = [n for n in texts if "/" not in n]
    for col, name in zip(st.columns(len(single)), single):
        col.download_button(name, texts[name], name, icon=":material/download:", key=f"cfg_file_{name}")
    st.subheader("Where the files of this deployment differ")
    try:
        found = _fresh(config_exchange.compare)
    except config_tables.ConfigError as e:
        st.error("The files have problems, so nothing is compared:")
        st.code(str(e), language=None)
    else:
        for name in found.missing:
            st.caption(f"No {name} in the folder: not compared.")
        if found.rows:
            st.dataframe(pd.DataFrame([{"state": r.state, "what": config_exchange.describe(r)} for r in found.rows]),
                         hide_index=True, width="stretch", column_config={"what": st.column_config.TextColumn(
                             width="large", help="Where they differ: the database's value → the file's")})
        else:
            st.caption("The files and the database are the same.")
    with st.expander("Fixed in code (config.py, settings.yaml): engines, Azure limit, models"):
        st.markdown(f"- **Engines:** {', '.join(config.ENGINES)}\n"
                    + "- **Azure limit:** " + ("none" if config.LLM_MONTHLY_LIMIT_USD is None else
                                               f"{config.LLM_MONTHLY_LIMIT_USD:.2f} USD a month") + "\n"
                    + "".join(f"- **{t}:** models {', '.join(v['batch_models'])}\n"
                              for t, v in config.TASKS.items() if v.get("batch_models")))


def change_log(editor):
    tables = ["", "brands", "prompts", "prompt_analyses", "analyses", "eval_cases", "marks", "redo_requests", "jobs",
              "pages", "replies", "domain_labels", "domain_types", "settings", "annotations"]
    table = st.selectbox("Table", tables, format_func=lambda t: t or "all")
    log = _fresh(qc.changes, 500, table or None)
    st.dataframe(log, hide_index=True, width="stretch",
                 column_config={"old": st.column_config.TextColumn(width="medium"),
                                "new": st.column_config.TextColumn(width="medium")})


def render(f=None):
    st.title("Configuration")
    st.caption("What the pipeline tracks and how the dashboard reads it. Every change is logged with its editor "
               "(Change log).")
    editor = c.editor_form("config")
    if msg := st.session_state.pop("cfg_saved", None):
        st.success(msg, icon=":material/check:")
    section = st.segmented_control("Section", SECTIONS, key="cfg_section", label_visibility="collapsed",
                                   **_initial("cfg_section", default=SECTIONS[0])) or SECTIONS[0]
    {"Brands": brands, "Prompts": prompts, "Analyses": analyses, "Domain labels": labels,
     "Site types": site_types, "Actions": actions, "Schedule": schedule, "Annotations": annotations,
     "Files": files, "Change log": change_log}[section](editor)
