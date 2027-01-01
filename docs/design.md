# The design of the web app

How the pages of the web app are built: a few principles, shared tokens, components written once, and rules for each
kind of page. The settings app (Streamlit) is not part of this.

## Principles

- **A piece is written once.** What two pages or two dashboard modules use is a component.
- **A page follows the rules of its kind,** so that whoever knows one page knows the next.
- **A page says what a tool says.** The rule and its tables: [mcp.md](mcp.md#pages-and-tools).
- **Phone as much as desktop,** light and dark, after the device.
- **Within reach:** on a phone what is touched (a fold, a sort link, a tab, the pager) is at least 44px high; the edge of
  a field or a button reaches 3:1 against what it lies on (`--line-control`); "Skip to content" comes first in the tab
  order and shows when it has the focus.
- **No script, no inline style, nothing from another site,** and words from outside are escaped
  ([development.md](development.md#web-pages)).

## Tokens

The colours, the system font and the spacing are variables of `:root` in `web/static/style.css`, which also has the
styles of the plain elements and the layout. A component's stylesheet uses the variables and holds no colour of its own.

## Components

One folder each, `web/templates/components/<name>/`:

| File | Holds |
|---|---|
| `<name>.html` | the macros, each with a comment on its arguments |
| `<name>.css` | all its styles, those for a phone too; left out when it has none |
| `examples.html` | `title`, `group`, `purpose` and `examples`, a list of (what it shows, markup), for the design pages |

The stylesheet the app serves is `style.css` followed by every component's, in the order of their names, built once when
the app starts.

A component may import another component, never a page or a module. A page calls the macro and doesn't write the
component's classes itself; the one exception is `text`, the title cell a page writes in its own rows of a table.

**Adding one:** the folder with its files. The group is one of `GROUPS` in `tools/design_system.py`. Tests hold every
component to the above.

## Kinds of page

Every page is of one kind: a dashboard, a list, a record, or custom (signing in and out, one's own account, a message).
A kind gives the parts and their order; a part that isn't needed is left out, never moved. Dashboards and lists are as
wide as the window; records and custom pages keep a reading width.

The kinds, their parts, which template and which address is which are data in `tools/page_kinds.py`, which the design
pages show and a test holds every page to. A new page gets its template and address there.

## Seeing it

```bash
.venv/bin/python tools/design_system.py
```

writes `design/` (git-ignored); open `design/index.html`. It has every component with its examples, the rules of each
kind, and every page of the app at desktop and phone width, light and dark, with the sample content of
`tools/design_samples.py`: the tests' fictional world, grown so that charts, long tables and second pages have something
to show, and an empty instance. A new page belongs in its list of addresses.
