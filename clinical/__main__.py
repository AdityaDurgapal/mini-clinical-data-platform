"""The command line: python -m clinical <command>."""

from __future__ import annotations

import argparse
import io
import sys
from datetime import date
from pathlib import Path

from clinical import __version__
from clinical.demo import run_demo
from clinical.pipeline import run
from clinical.privacy import DEFAULT_KEY
from clinical.questions import BREAKDOWNS, RESEARCH_QUESTION, Question, QuestionError, ask, find_codes
from clinical.reading import InputError
from clinical.release import ReleaseRefused
from clinical.report import AccountingError
from clinical.sample import sample_folder


def main(arguments: list[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        if isinstance(stream, io.TextIOWrapper):
            stream.reconfigure(errors="replace")  # print "?" rather than stop when the console lacks a character
    args = _parser().parse_args(arguments)
    try:
        return int(args.command(args))
    except ReleaseRefused as error:
        print(f"Release refused. {error}", file=sys.stderr)
        return 3
    except (InputError, QuestionError, AccountingError) as error:
        print(f"Error: {error}", file=sys.stderr)
        return 2


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="python -m clinical", description="Mini Clinical Data Platform")
    parser.add_argument("--version", action="version", version=__version__)
    commands = parser.add_subparsers(required=True, metavar="command")

    build = commands.add_parser("run", help="clean a data folder and answer the research question")
    build.add_argument("--data", type=Path, required=True, help="folder with the four CSV files")
    build.add_argument("--out", type=Path, required=True, help="folder for the results")
    _add_key(build)
    build.add_argument("--as-of", type=_day, help="dates after this day are in the future, YYYY-MM-DD (default: today)")
    build.add_argument("--no-date-shift", action="store_true", help="keep the real dates, to compare answers")
    build.set_defaults(command=_run)

    question = commands.add_parser(
        "ask",
        help="count patients",
        description='Example: ask --out out --has "diagnosis 44054006" --without "drug metformin" --by sex',
    )
    question.add_argument("--out", type=Path, required=True, help="folder given to 'run'")
    question.add_argument("--has", action="append", default=[], metavar="CONDITION")
    question.add_argument("--without", action="append", default=[], metavar="CONDITION")
    question.add_argument("--by", choices=list(BREAKDOWNS), help="split the count into groups")
    question.add_argument("--research-question", action="store_true", help="ask the question from the brief")
    _add_strict(question)
    question.set_defaults(command=_ask)

    codes = commands.add_parser("codes", help="look up the code of a diagnosis, drug or test")
    codes.add_argument("--out", type=Path, required=True)
    codes.add_argument("words")
    codes.set_defaults(command=_codes)

    serve = commands.add_parser("serve", help="start the HTTP API on this computer")
    serve.add_argument("--out", type=Path, required=True)
    serve.add_argument("--port", type=int, default=8000)
    _add_strict(serve)
    serve.set_defaults(command=_serve)

    demo = commands.add_parser("demo", help="show the answer and the response to bad inputs")
    demo.add_argument("--data", type=Path, help="use a copy of this folder instead of the invented sample")
    demo.set_defaults(command=_demo)

    sample = commands.add_parser("sample", help="write the invented sample data")
    sample.add_argument("--out", type=Path, required=True)
    sample.set_defaults(command=_sample)
    return parser


def _add_key(command: argparse.ArgumentParser) -> None:
    command.add_argument(
        "--key",
        type=Path,
        default=DEFAULT_KEY,
        help="secret key file, created by 'run' (default: %(default)s)",
    )


def _add_strict(command: argparse.ArgumentParser) -> None:
    command.add_argument(
        "--strict",
        action="store_true",
        help="also refuse a question if, together with earlier --strict ones, it would reveal a group under the minimum",
    )
    _add_key(command)


def _day(text: str) -> str:
    return date.fromisoformat(text).isoformat()


def _run(args: argparse.Namespace) -> int:
    result = run(args.data, args.out, args.key, args.as_of, not args.no_date_shift)
    print(f"{'File':<14}{'Read':>12}{'Loaded':>12}{'Repeats':>10}{'Rejected':>10}")
    for tally in result.tallies:
        print(f"{tally.file:<14}{tally.read:>12,}{tally.loaded:>12,}{tally.repeats:>10,}{tally.rejected:>10,}")
    print(f"\nResearch question: {result.answer.text}")
    for doubt in result.doubts:
        print(f"Please check: {doubt}")
    print(f"Every release check passed. Finished in {result.seconds:.0f} seconds; see report.md in the output folder.")
    return 0


def _ask(args: argparse.Namespace) -> int:
    question = RESEARCH_QUESTION if args.research_question else Question(tuple(args.has), tuple(args.without), args.by)
    answer = ask(args.out, question, args.key.parent if args.strict else None)
    print(answer.text)
    for name, count in answer.groups.items():
        print(f"  {name:<20}{'hidden' if count is None else count}")
    return 0


def _codes(args: argparse.Namespace) -> int:
    for kind, code, text in find_codes(args.out, args.words):
        print(f"{kind} {code:<18}{text}")
    return 0


def _serve(args: argparse.Namespace) -> int:
    import uvicorn

    from clinical.api import create_app

    print(f"Try it at http://127.0.0.1:{args.port}/docs")
    uvicorn.run(
        create_app(args.out, args.key.parent if args.strict else None), host="127.0.0.1", port=args.port, access_log=False
    )
    return 0


def _demo(args: argparse.Namespace) -> int:
    result = run_demo(args.data)
    print("All checks passed." if result.passed else "Something failed; see FAIL above.")
    return 0 if result.passed else 1


def _sample(args: argparse.Namespace) -> int:
    sample_folder().write(args.out)
    print("Wrote the four invented files. The answer to the research question is 12 patients.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
