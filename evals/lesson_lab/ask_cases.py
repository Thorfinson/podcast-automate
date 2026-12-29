"""Asks the live agent of a lesson what learners might say, several at once, and prints answers and times.

``python evals/lesson_lab/ask_cases.py [moon] [--model claude-haiku-5-5] [--effort low] [--only explain]``. Real calls on
the Claude subscription. The cases are in the lesson's ``cases.json``; ``understood`` says whether an explanation counts.
"""
import argparse
import json
import statistics
import sys
import time
from concurrent.futures import ThreadPoolExecutor

import serve

def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("lesson", nargs="?", default="moon")
    parser.add_argument("--model", default=serve.MODEL)
    parser.add_argument("--effort", default=serve.EFFORT)
    parser.add_argument("--only", choices=("why", "explain"))
    options = parser.parse_args()

    def run(case):
        started = time.monotonic()
        question = serve.Question(lesson=options.lesson, mode=case["mode"], text=case["text"], step=steps[case["mode"]],
                                  history=case.get("history", []))
        try:
            return case, serve.answer(question, model=options.model, effort=options.effort), time.monotonic() - started
        except serve.AppError as exc:
            return case, {"error": exc.code, "say": str(exc)[:200]}, time.monotonic() - started

    folder = serve.LAB / "lessons" / options.lesson
    lesson = json.loads((folder / "lesson.json").read_text(encoding="utf-8"))
    steps = {"explain": next(step["id"] for step in lesson["steps"] if "explain" in step), "why": lesson["steps"][3]["id"]}
    cases = [case for case in json.loads((folder / "cases.json").read_text(encoding="utf-8")) if options.only in (None, case["mode"])]
    with ThreadPoolExecutor(4) as pool:
        results = list(pool.map(run, cases))
    wrong = 0
    for case, data, seconds in results:
        mode, text, expect = case["mode"], case["text"], case.get("understood")
        good = "error" not in data and (expect is None or data["understood"] == expect)
        wrong += not good
        shown = ", ".join(item["action"] for item in data.get("show", [])) or "-"
        more = (f"understood={data.get('understood')} heard={data.get('heard')}" if mode == "explain" else
                f"basis={data.get('basis')}")
        print(f"{'ok ' if good else 'BAD'} {seconds:5.1f} s  {text[:90]}\n      {data['say']}\n      "
              f"[{shown}] {more} {data.get('error', '')}")
    times = [seconds for *_, seconds in results]
    print(f"\n{options.model} {options.effort}: {len(results) - wrong} of {len(results)} as expected, "
          f"median {statistics.median(times):.1f} s, longest {max(times):.1f} s, four at a time")
    return 1 if wrong else 0


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    sys.exit(main())
