"""Inspect top-k evidence and score only explicitly judged query-document pairs."""
import argparse
import csv
import json
import math
import time
from pathlib import Path
from statistics import mean

import numpy as np

from evaluate_generation import TRIAGE_CASES
from retrieval import build_retriever
from ticket_data import DEFAULT_CSV, TicketDataset, split_tickets


def rank_examples(queries, retriever, k, timings=None, unfiltered=False):
    rankings = {}
    for ticket in queries:
        query_id = ticket["ticket_id"]
        hits = []
        start = time.perf_counter()
        search = retriever.rank if unfiltered else retriever.invoke
        documents = search(ticket["text"])
        if timings is not None:
            timings.append(1000 * (time.perf_counter() - start))
        for doc in documents:
            if doc.metadata["ticket_id"] == query_id:
                raise ValueError("Evaluation ticket in retrieval index")
            hits.append({**doc.metadata, "text": doc.page_content})
        rankings[query_id] = hits[:k]
    return rankings


def read_judgments(path):
    judgments = {}
    if path:
        with path.open(encoding="utf-8-sig", newline="") as f:
            for row in csv.DictReader(f):
                if not row["grade"].strip():
                    continue
                key = (int(row["query_id"]), int(row["ticket_id"]))
                grade = int(row["grade"])
                if grade not in [0, 1, 2] or key in judgments:
                    raise ValueError("Grade each pair once using 0, 1 or 2")
                judgments[key] = grade
    return judgments


def metrics(rankings, judgments, k, min_score=None):
    # Unknown pairs stay unknown. Recall and ideal DCG use only the judged pool.
    rows = []
    for query_id, hits in rankings.items():
        hits = hits[:k]
        grades = [judgments.get((query_id, h["ticket_id"])) for h in hits]
        pool = [grade for (qid, _), grade in judgments.items() if qid == query_id]
        if None in grades or not pool:
            continue
        if min_score is not None:
            grades = [grade for h, grade in zip(hits, grades)
                      if h.get("rerank_score", h.get("retrieval_score")) >= min_score]
        relevant = [i for i, grade in enumerate(grades, 1) if grade == 2]
        positives = pool.count(2)
        ideal = sorted(pool, reverse=True)[:k]

        def dcg(values):
            return sum((2 ** g - 1) / math.log2(rank + 1) for rank, g in enumerate(values, 1))

        rows.append({"query_id": query_id, "returned": len(grades), "relevant": len(relevant),
                     "precision": len(relevant) / k,
                     "pooled_recall": len(relevant) / positives if positives else None,
                     "rr": 1 / relevant[0] if relevant else 0,
                     "ndcg": dcg(grades) / dcg(ideal) if dcg(ideal) else None})

    summary = {"k": k, "queries": len(rankings), "fully_judged": len(rows)}
    returned = sum(r["returned"] for r in rows)
    relevant = sum(r["relevant"] for r in rows)
    summary.update({"returned": returned, "relevant": relevant, "min_score": min_score,
                    "abstained": sum(not r["returned"] for r in rows),
                    "no_relevant": sum(not r["relevant"] for r in rows),
                    "returned_precision": relevant / returned if returned else None})
    for key in ["precision", "pooled_recall", "rr", "ndcg"]:
        values = [r[key] for r in rows if r[key] is not None]
        summary[key] = mean(values) if values else None
    return {"summary": summary, "per_query": rows}


def write_scores(output, results, judgments):
    """Keep a compact audit trail without the ticket text or historical routing labels."""
    with (output / "scores.csv").open("w", newline="", encoding="utf-8") as f:
        writer = csv.writer(f, lineterminator="\n")
        writer.writerow(["method", "query_id", "rank", "ticket_id", "grade", "retrieval_score",
                         "bm25_rank", "dense_rank", "rerank_score", "min_score", "kept"])
        for name, report in results.items():
            threshold = report.get("filtered", {}).get("min_score")
            rankings = json.loads((output / f"{name}.json").read_text())["rankings"]
            for qid, hits in rankings.items():
                for rank, hit in enumerate(hits, 1):
                    tid = hit["ticket_id"]
                    score = hit.get("rerank_score", hit["retrieval_score"])
                    writer.writerow([name, qid, rank, tid, judgments.get((int(qid), tid), ""),
                                     hit["retrieval_score"], hit.get("bm25_rank"), hit.get("dense_rank"),
                                     hit.get("rerank_score"), threshold, threshold is None or score >= threshold])


def evaluate_retrieval(args):
    dataset = TicketDataset(args.input_csv)
    splits = split_tickets(dataset.load_ticket(include_history=True))
    dev = {t["ticket_id"]: t for t in splits["dev"]}
    examples = json.loads(TRIAGE_CASES.read_text(encoding="utf-8"))
    queries = []
    for item in examples:
        ticket = dev[item["ticket_id"]]
        if item["text"] != ticket["text"]:
            raise ValueError("Check fixture and dataset versions")
        queries.append(ticket)

    judgments = read_judgments(args.judgments)
    if args.judgments and any((args.output / name).resolve() == args.judgments.resolve()
                              for name in ("review.csv", "scores.csv")):
        raise ValueError("Keep the labeled judgments in a separate file")
    pool = {}
    args.output.mkdir(exist_ok=True, parents=True)
    train = splits["train"][:args.history_size]
    summary = {"dataset_sha256": dataset.fingerprint(), "train_count": len(train),
               "judgments": args.judgments.name if args.judgments else None,
               "query_ids": [q["ticket_id"] for q in queries], "judged_pairs": len(judgments),
               "candidates": args.candidates, "rrf_k": args.rrf_k, "results": {}}
    for method in args.methods:
        embedding = args.embedding_model if method in ("dense", "hybrid") else None
        rerankers = [None, args.reranker] if args.compare_reranker else [args.reranker]
        for reranker in rerankers:
            threshold = None if args.compare_reranker and not reranker else args.min_score
            started = time.perf_counter()
            retriever = build_retriever(train, method, args.candidates, reranker, embedding,
                                        threshold, args.rrf_k)
            setup_seconds = round(time.perf_counter() - started, 3)
            # Review the same raw top-k even if filtering would hide unjudged hits.
            timings = []
            rankings = rank_examples(queries, retriever, args.k, timings, unfiltered=True)
            name = method + ("_reranked" if reranker else "")
            result = metrics(rankings, judgments, args.k)
            report = {"embedding_model": embedding, "reranker": reranker,
                      "setup_seconds": setup_seconds, "p50_ms": round(float(np.median(timings)), 3),
                      "p95_ms": round(float(np.percentile(timings, 95)), 3),
                      "raw": result["summary"]}
            if threshold is not None:
                result["filtered"] = metrics(rankings, judgments, args.k, threshold)
                report["filtered"] = result["filtered"]["summary"]
            summary["results"][name] = report
            result.update({"method": method, "reranker": reranker, "embedding_model": embedding,
                           "candidates": args.candidates, "dataset_sha256": summary["dataset_sha256"],
                           "train_count": len(train), "rrf_k": args.rrf_k, "rankings": rankings})
            print(name, report.get("filtered", report["raw"]), flush=True)
            (args.output / f"{name}.json").write_text(json.dumps(result, indent=2, ensure_ascii=False))
            for qid, hits in rankings.items():
                for hit in hits:
                    pool[qid, hit["ticket_id"]] = hit["text"]
    (args.output / "summary.json").write_text(json.dumps(summary, indent=2) + "\n")

    write_scores(args.output, summary["results"], judgments)

    # Keep manual judgments separate so another run cannot overwrite them.
    review = args.output / "review.csv"
    with review.open("w", newline="", encoding="utf-8-sig") as f:
        writer = csv.writer(f)
        writer.writerow(["query_id", "ticket_id", "grade", "query_text", "candidate_text"])
        for (qid, tid), text in sorted(pool.items()):
            writer.writerow([qid, tid, judgments.get((qid, tid), ""), dev[qid]["text"], text])


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--methods", nargs="+", choices=["bm25", "tfidf", "dense", "hybrid"], default=["tfidf", "bm25"])
    parser.add_argument("--candidates", type=int, default=10)
    parser.add_argument("--k", type=int, default=3)
    parser.add_argument("--embedding_model", default="models/tiny")
    parser.add_argument("--compare_reranker", action="store_true")
    parser.add_argument("--min_score", type=float)
    parser.add_argument("--rrf_k", type=int, default=60)
    parser.add_argument("--history_size", type=int)
    parser.add_argument("--reranker")
    parser.add_argument("--judgments", type=Path)
    parser.add_argument("--input_csv", default=DEFAULT_CSV)
    parser.add_argument("--output", type=Path, default=Path("runs/retrieval"))
    args = parser.parse_args()
    if not 1 <= args.k <= args.candidates:
        parser.error("Choose 1 <= k <= candidates")
    if args.compare_reranker and not args.reranker:
        parser.error("--compare_reranker needs --reranker")
    if args.history_size is not None and args.history_size < 1:
        parser.error("Choose a positive --history_size")
    evaluate_retrieval(args)
