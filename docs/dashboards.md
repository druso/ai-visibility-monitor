# Dashboards

The dashboards of the web app ([accounts.md](accounts.md)): pages made of **modules**, each a question to the data and a
way to draw its answer. A dashboard is a row of the database, not code, so each instance has its own. They need accounts;
the Streamlit dashboard is another thing and doesn't show them.

## On the web

- **Overview, Sources and Actions** are there from the start. They come from `src/dashboards/starters/`, written once,
  when the database gets its `dashboards` table: a later release never changes yours.
- **The menu** lists the pinned ones, in their order; "All dashboards" lists every one. The app opens on the first pinned.
- **The filters** above a dashboard (window, engines, prompt groups, perspective) hold for the whole page and are in its
  address, so a link shows the same thing to whoever may read. A module with filters of its own keeps them: it shows what
  both let through, and says so when that is nothing.
- **A module that can't be answered** says why in its place; the others still show.
- **Figures, lists of answers and actions link** to the answers and pages behind them. Under each module, what its
  measures mean.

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
| `breakdown` | one measure by one or two splits, or several measures by one | `get_figures` |
| `distribution` | the share of every value of an analysis field | `get_figures` |
| `answers` | a list of at most 20 answers, with what an analysis found in them and its quotes | `find_answers` |
| `sources` | the sites or pages cited, whose they are, or which name competitors and not us | `get_sources` |
| `actions` | what to do next, with the evidence | `get_actions` |
| `text` | a note, in Markdown; its links lead only to pages of the app | |

Every module takes `title`, `note` (a line under the title) and `width` (`full`, or `half` to sit next to another). The rest
are **the inputs of the tool it asks**, with the same names, values and checks, so what an assistant can ask can be put on
a dashboard as it is. The window and the perspective are never a module's own: they are the page's.

Adding a kind of module: [development.md](development.md#dashboards-on-the-web).
