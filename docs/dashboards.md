# Dashboards

The dashboards of the web app ([accounts.md](accounts.md)): pages made of **modules**, each a question to the data and a
way to draw its answer. A dashboard is a row of the database, not code, so each instance has its own. They need accounts.

## On the web

- **Overview, Sources and Actions** are there from the start. They come from `src/dashboards/starters/`, written once,
  when the database gets its `dashboards` table: a later release never changes yours. A new instance whose configuration folder
  has a [`dashboards/`](#as-files) starts from that instead.
- **The menu** lists the pinned ones, in their order; "All dashboards" lists every one. The app opens on the first pinned.
- **The filters** (window, engines, prompt groups, prompts, perspective) fold out of the line above a dashboard that says
  what is shown. They hold for the whole page and are in its address, so a link shows the same thing to whoever may read. A module with filters of its own keeps them: it shows what
  both let through, and says so when that is nothing.
- **Our brands** and their total are marked in our colour and bold, in bars and tables; the total comes first, set apart.
  Unless a module says `sort`, brands, sites, pages and what an analysis found go by their value, highest first, and
  prompts, groups, engines and weeks keep their order. `get_figures` gives its rows in the same order, before any limit.
- **A chart** names its lines at their ends where its box is wide, and under itself where it is narrow (a phone, a half-width
  module), where the plot takes the whole width. A single line has no legend.
- **A list of sources** shows a few columns of each: a page by its address, which links to the page as we read it; a site
  linking to the answers that cite it; the engines only where not all of them cite. The rest is on the page's record and in
  the tool.
- **A module that can't be answered** says so in its place, with the reason folded for those who may configure; the others
  still show. A figure of no answer says that none meets its measure's condition.
- **Figures, bars, cells of tables, lists of answers and actions link** to the answers and pages behind them. Each of the two
  counts of a figure is a link of its own, to exactly the answers it counts: those that count (`k`) and all that were asked
  (`n`), with the same filters. Where no filter of the list of answers says that (a figure about cited pages or by week, a
  share of units other than answers, an average's counterpart to `k`, the whole of an analysis that hasn't read every
  answer), it is plain text. Under each module, what its measures mean.
- **An action** says what to do in words (the question, the engine by its name), why, and which figure would show that it
  worked. Opened, it links to all the answers it was made from, where the list of answers can say which they are, and shows
  at most three of them.
- **What an analysis found is written as words** ("too dear" for `too_dear`). The filters, the addresses and the tools keep the codes.
- **A module without figures** says whether its analysis hasn't read any of these answers, or no answer passes its filters.

## Changing one

Editors and admins ask their assistant, and the line that says so leads to how one is connected; the web only shows. For example: "Add a dashboard with why people hesitate, by engine",
"Put the sources first in the menu", "Undo what I did to the overview". On a dashboard they see its key, to name it, and a link
to its history.

- **A preview first, then `apply_change`.** Nobody approves a dashboard: the assistant may apply it at once. How the steps work:
  [mcp.md](mcp.md#changing-something).
- **What is left out stays as it is,** but `modules` is always the whole list. The preview names each module added, changed, moved and
  removed, and gives what the new and changed ones show.
- **Refused,** with the module and the reason: a metric, field, filter or setting that doesn't exist, a question that can't be answered
  or drawn, more than 12 modules, a note with HTML, an image or an outside link. Before the first collection has ended only the form
  is checked.
- **Said, not refused:** a module that shows nothing today, figures on fewer than 30 answers, an analysis that can't be read from
  another of your brands, "our sites" for a brand of yours without one, something the configuration doesn't have any more,
  another page the app would open on.
- **A copy** (`copy_from`) takes the title, description, window and modules of another dashboard, or of a starter as this release
  ships it: `starter:overview`. That is how an instance gets a newer starter, or a deleted one back.
- **Every earlier state can be restored,** a deleted dashboard too, from the change log.

## When the configuration changes

A module can name an analysis's field or value, a brand, a prompt or a prompt group. When one goes (a new version of the analysis
drops the field, the brand is renamed, the prompt is switched off), nothing is repaired by itself:

- **The module says what is gone,** in its place. It goes on counting the answers from before, where there are any; the other
  modules aren't touched. It is right again when the thing is back, for example with the earlier version of the analysis.
- **Configuration › Dashboards** lists every such module, as `get_config` does (section `dashboards`, `to_review`).
- **Before an import,** `configuration.py compare` names those it would cause ([configuration.md](configuration.md#importing-and-exporting)).

## As files

`python src/configuration.py export dashboards --to <folder>` writes `dashboards/<key>.yaml` each, in the form of the
[starters](../src/dashboards/starters/overview.yaml); `compare` and `import` take them back, as any other configuration. An import
adds what is new, changes only with `--changed`, deletes nothing, and is in the change log, so it can be undone from an assistant.

Assistants read them with `get_dashboard` ([mcp.md](mcp.md#the-tools)): the list and the kinds of module, one dashboard
as it is stored, or what its modules show.

## What a dashboard is

| Setting | |
|---|---|
| `key` | in its address: lowercase letters, digits and `-`, at most 40 |
| `title`, `description` | |
| `weeks` | the window it opens on, 4 by default |
| `pinned`, `position` | in the menu, and where |
| `modules` | from 1 to 12, in order |

## Modules

```yaml
- shows: breakdown
  title: Where we are visible
  note: Visibility by prompt group and engine.
  width: half
  measures: [visibility]
  by: [group, engine]
```

| `shows` | Gives | Asks |
|---|---|---|
| `figure` | one figure, with its range and its change | `get_figures` |
| `trend` | one measure over time, as at most 6 lines; `top`: us and that many competitors | `get_figures`, by week |
| `breakdown` | one measure by one or two splits, or several measures by one; bars, or a table when there are columns: the second split, the measures, or the values of a field | `get_figures` |
| `distribution` | the share of every value of an analysis field | `get_figures` |
| `answers` | a list of at most 20 answers, with what an analysis found in them and its quotes | `find_answers` |
| `sources` | the sites or pages cited, whose they are, or which name competitors and not us | `get_sources` |
| `actions` | what to do next, with the evidence | `get_actions` |
| `text` | a note, in Markdown; its links lead only to pages of the app | |

Every module takes `title`, `note` (a line under the title) and `width` (`full`, or `half` to sit next to another). The rest
are **the inputs of the tool it asks**, with the same names, values and checks, so what an assistant can ask can be put on
a dashboard as it is. The window and the perspective are never a module's own: they are the page's.

Adding a kind of module: [development.md](development.md#dashboards-on-the-web).
