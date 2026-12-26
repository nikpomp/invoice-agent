"""Score an extractor on the labelled invoices.

    python -m evals.run --extractor rules
    python -m evals.run --extractor llm --limit 10
"""
import argparse
import json
import statistics
import time
from collections import defaultdict

from app.extract import InvoiceFields, extract_with_llm, extract_with_rules, pdf_text, ungrounded_fields
from app.llm import LLMError, get_llm
from evals.generate import DATA


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--extractor", choices=["rules", "llm"], default="rules")
    parser.add_argument("--limit", type=int, help="invoices per split, to control cost")
    parser.add_argument("--split", choices=["dev", "held_out"], help="score only one split")
    parser.add_argument("--delay", type=float, default=0, help="seconds between calls, for rate-limited keys")
    args = parser.parse_args()
    llm = get_llm() if args.extractor == "llm" else None
    if args.extractor == "llm" and llm is None:
        raise SystemExit("Set LLM_API_KEY and LLM_MODEL first")

    by_split = defaultdict(list)
    for label in json.loads((DATA / "labels.json").read_text()):
        if args.split in (None, label["split"]):
            by_split[label["split"]].append(label)

    for split, labels in by_split.items():
        # Take every nth invoice so a limited run still covers each layout.
        step = max(1, len(labels) // args.limit) if args.limit else 1
        labels = labels[::step][: args.limit]
        correct, perfect, silent, failed, seconds = defaultdict(int), 0, 0, 0, []
        for label in labels:
            text = pdf_text((DATA / label["file"]).read_bytes())
            truth = InvoiceFields.model_validate(label["fields"])
            start = time.perf_counter()
            try:
                got = extract_with_llm(text, llm) if llm else extract_with_rules(text)
            except LLMError as exc:
                print(f"  {label['file']}: {exc}")
                failed += 1
                got = InvoiceFields()
            seconds.append(time.perf_counter() - start)
            time.sleep(args.delay)
            wrong = [f for f in InvoiceFields.model_fields if getattr(got, f) != getattr(truth, f)]
            for field in InvoiceFields.model_fields:
                correct[field] += field not in wrong
            perfect += not wrong
            flagged = ungrounded_fields(got, text)
            # Dangerous errors: a wrong value that is neither blank nor flagged.
            silent += any(getattr(got, f) is not None and f not in flagged for f in wrong)
        n = len(labels)
        print(f"\n{split}: {n} invoices, extractor={args.extractor}")
        for field, count in correct.items():
            print(f"  {field:15} {count / n:6.1%}")
        print(f"  {'all fields':15} {sum(correct.values()) / (n * len(correct)):6.1%}")
        print(f"  fully correct: {perfect}/{n}   wrong value not blank or flagged: {silent}/{n}   failed calls: {failed}")
        print(f"  median time: {statistics.median(seconds) * 1000:.1f} ms")
    if llm:
        print(f"\nusage: {llm.usage}")


if __name__ == "__main__":
    main()
