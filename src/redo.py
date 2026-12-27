"""Make the past again, on request. A change of the parsers, the rules, the brands, the labels or an analysis is for what
is collected from then on; past records follow only when someone asks, here or in the app. Every request is kept
(storage/redo_requests.py), and one that is stopped goes on at the next tick.

    python src/redo.py extraction   # read the stored replies and pages that other parsers or rules read
    python src/redo.py light        # today's light analysis: rules, brands, labels
    python src/redo.py llm --analysis my_analysis [--version 1a2b3c4d5e]   # want this version (default: the current one)
                                    # for past records: what is missing, failed or out of step is analysed. Paid
        --from 2026-11-01 --to 2026-11-30 --prompts 1-25,48   # which answers; default all (llm: the prompts the
                                                              # analysis is switched on for)
        --dry-run                   # what it would do and cost, nothing else
        --yes                       # llm, failed: don't ask

    python src/redo.py failed       # try again what failed for good: replies of the latest collection, links, pages,
                                    # LLM analyses; --dry-run lists them, with their reasons and what each costs
    python src/redo.py failed analysis page:311   # ... only these kinds or lines

    python src/redo.py list         # the open requests and the last ones done
    python src/redo.py approve 4    # yes to the LLM analyses that request 4 brings
    python src/redo.py decline 4    # no

extraction and light call no API. The Google redirects that a newer parser finds in a stored reply are looked up by the
next ticks without another yes, for up to the cost that extraction and its --dry-run print; nothing else is spent. The
LLM analyses they bring wait until someone says yes; the next ticks then run them, after what new collections need,
within the monthly limit. A command takes the ticks' lock, except
while it waits for your answer: while a tick runs, it changes nothing and says so.
"""
import argparse
import os
import sys

import past
from analysis import light
from extraction.store import write_coverage
from storage import config_tables, db, logs, redo_requests, retries
from storage.config_tables import ConfigError
from storage.lock import tick_lock
from storage.redo_requests import analyses
from tasks import analyse


BRINGS = ("LLM analyses that this brings, also those never made for these answers (of an analysis switched on since), "
          "wait for a yes.")


def counted(n, one, many):
    return f"{n:,} {one if n == 1 else many}"


def print_status(s):
    print(f"[{s['id']}] {s['about']}: {s['state']}. Asked by {s['editor']}, {s['requested_at'][:16]} UTC."
          + (f" {s['did']}." if s["did"] else ""))
    if s["links"][0]:
        print(f"    {redo_requests.links_text(*s['links'])}: the next ticks do it.")
    if s["answerable"]:
        print(f"    {analyses(s['waits'])} waiting for a yes, estimated "
              f"cost {redo_requests.money(s['cost'], s['roughly'])}: `python src/redo.py approve {s['id']}` or "
              f"`decline {s['id']}`.")


def work(con, request_id, kind):
    """The request's own work, at once."""
    lines, errors = past.work(con, kinds=(kind,), only=request_id)
    for line in lines:
        print(f"{line[0].upper()}{line[1:]}.")
    print_status(redo_requests.status(con, redo_requests.get(con, request_id)))
    if errors:
        raise SystemExit(f"{counted(errors, 'error', 'errors')} (tracebacks above): what met one stays as it was. Ask "
                         "again.")


def extraction(con, args, about):
    if args.dry_run:
        counts, numbers, cost, links = past.try_extraction(con, about)
        print("Would be: " + (", ".join(f"{k} {v}" for k, v in counts.items()) or "nothing to do")
              + (f"; it would bring {analyses(numbers.total())}, to wait for a yes (estimated cost "
                 f"{redo_requests.money(*cost)})" if numbers else "")
              + (f"; {redo_requests.links_text(*links)}, without another yes" if links[0] else "")
              + ". New answers are read with today's brands and labels.")
        return
    work(con, redo_requests.ask(con, args.editor, "extraction", about), "extraction")


def light_analysis(con, args, about):
    p = redo_requests.light_preview(con, about, light.version(con))
    changed = p["settings"]
    print(f"{counted(p['answers'], 'past answer', 'past answers')} read with earlier rules or settings, and "
          f"{counted(p['texts'], 'page text', 'page texts')} they were read with (other answers may share these)."
          + (f" Changed since: {', '.join(changed[:10])}{' …' if len(changed) > 10 else ''} ({len(changed)})."
             if changed else "")
          + (f" {BRINGS}" if p["answers"] else ""))
    if args.dry_run or not p["answers"]:
        return
    work(con, redo_requests.ask(con, args.editor, "light", about), "light")


def llm(con, args, about):
    """Its preview; the question and what a yes does, if there is anything to analyse."""
    d = analyse.definition(con, args.analysis, args.version)
    if d is None:
        raise ConfigError(f"no analysis {args.analysis}" + (f" of version {args.version}" if args.version else ""))
    p = redo_requests.llm_preview(con, d["name"], d["version"], about)
    print(f"{d['name']} {d['version']}: {counted(p['records'], 'past record', 'past records')} to analyse"
          + (f" ({', '.join(f'{r} {n}' for r, n in p['reasons'].items())})" if p["reasons"] else "")
          + f"; estimated cost {redo_requests.money(p['cost'], p['about'])}, "
          + ("no monthly limit" if p["left"] is None else f"${p['left']:.2f} left of this month's limit") + ".")
    if args.dry_run or not p["records"]:
        return None
    return "Analyse them?", lambda con: work(con, redo_requests.ask(
        con, args.editor, "llm", about, d["name"], d["version"], p["records"], p["cost"]), "llm")


def failed(con, args):
    """The list; the question and what a yes does, if there is anything to try again."""
    rows = retries.failed(con)
    if args.lines:
        names = {name for r in rows for name in (r["what"], f"{r['what']}:{r['id']}")} | retries.KINDS.keys()
        if unknown := [x for x in args.lines if x not in names]:
            raise ConfigError(f"nothing that failed is called {', '.join(unknown)}: --dry-run lists them")
        rows = [r for r in rows if {r["what"], f"{r['what']}:{r['id']}"} & set(args.lines)]
    for r in rows:
        print(f"{r['what']}:{r['id']} {r['item'][:150]}\n    {(r['reason'] or 'no reason kept')[:200]} "
              f"({(r['at'] or 'no date')[:16]}, {counted(r['attempts'], 'attempt', 'attempts')}); again: {r['price']}")
    print(f"{counted(len(rows), 'thing', 'things')} failed for good"
          + (f"; trying again costs {retries.total(rows)}." if rows else "."))
    if args.dry_run or not rows:
        return None
    return "Try them again?", lambda con: try_again(con, args.editor, rows, not args.lines)


def try_again(con, editor, rows, everything):
    done = retries.again_as_shown(con, editor, rows, everything)
    print(f"Queued: {', '.join(f'{what} {n}' for what, n in done.items()) or 'nothing'}. The next ticks do the work.")


def list_requests(con):
    now, before = redo_requests.open_requests(con), redo_requests.last_done(con)
    for title, rows in (("Open", now), ("Last ones over", before)):
        print(f"{title}: " + ("" if rows else "none."))
        for s in rows:
            print_status(s)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name, text in (("extraction", "read the stored replies and pages again"), ("light", "today's light analysis"),
                       ("llm", "a version wanted for past records (paid)")):
        p = sub.add_parser(name, help=text)
        p.add_argument("--from", dest="date_from", metavar="YYYY-MM-DD", help="answers collected on this day or later")
        p.add_argument("--to", dest="date_to", metavar="YYYY-MM-DD", help="... on this day or earlier")
        p.add_argument("--prompts", help="prompt numbers and ranges, e.g. 1-25,48 (default: all)")
        p.add_argument("--dry-run", action="store_true", help="say what it would do")
        if name == "llm":
            p.add_argument("--analysis", required=True)
            p.add_argument("--version", help="default: the current one")
            p.add_argument("--yes", action="store_true", help="don't ask")
    p = sub.add_parser("failed", help="try again what failed for good")
    p.add_argument("lines", nargs="*", metavar="KIND[:ID]", help=f"only these ({', '.join(retries.KINDS)}; default: all)")
    p.add_argument("--dry-run", action="store_true", help="list them")
    p.add_argument("--yes", action="store_true", help="don't ask")
    sub.add_parser("list", help="the open requests and the last ones done")
    for name in ("approve", "decline"):
        sub.add_parser(name).add_argument("id", type=int)
    for p in sub.choices.values():
        p.add_argument("--editor", default=os.environ.get("USER") or "cli", help="name for the change log")
    args = ap.parse_args()
    if not (asks := locked(lambda con: run(con, args))):
        return
    question, act = asks
    if args.yes or input(f"{question} [y/N] ").strip().lower() in ("y", "yes"):   # no lock while a person thinks
        locked(act)
    else:
        print("Nothing was changed.")


def locked(act):
    """act(con) with the ticks' lock."""
    with tick_lock() as got:
        if not got:
            sys.exit("A tick is running: try again when it has finished. Nothing was changed.")
        con = db.connect()
        try:
            return act(con)
        except ConfigError as e:
            raise SystemExit(f"Refused: {e}.") from None
        finally:
            con.close()


def run(con, args):
    db.seed(con)
    write_coverage(con)
    if args.cmd == "list":
        return list_requests(con)
    if args.cmd == "failed":
        return failed(con, args)
    if args.cmd == "approve":
        n = redo_requests.approve(con, args.editor, args.id)
        return print(f"Request {args.id}: {analyses(n)} approved. The next ticks run them.")
    if args.cmd == "decline":
        n = redo_requests.decline(con, args.editor, args.id)
        return print(f"Request {args.id}: declined, {analyses(n)} won't run.")
    analyse.load_definitions(con)
    about = redo_requests.scope(args.date_from, args.date_to, args.prompts and config_tables.prompt_ids(
        con, args.prompts, active=False))
    return {"extraction": extraction, "light": light_analysis, "llm": llm}[args.cmd](con, args, about)


if __name__ == "__main__":
    with logs.capture("redo"):   # the whole output, kept in the database (storage/logs.py)
        main()
