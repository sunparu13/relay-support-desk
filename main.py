"""Run one experiment. Save each prediction before processing the next ticket."""
import argparse
import hashlib
import json
import os
import time
from pathlib import Path

from baseline import Baseline
from evaluate import evaluate_file
from ticket_data import DEFAULT_CSV, TicketDataset, split_tickets


def read_checkpoint(path, config, tickets):
    path.parent.mkdir(parents=True, exist_ok=True)
    metadata = path.with_suffix(".config.json")
    if metadata.exists():
        if json.loads(metadata.read_text()) != config:
            raise ValueError("Run settings changed. Use a new --output path.")
    else:
        if path.exists() and path.stat().st_size:
            raise ValueError("Existing output has no run settings")
        metadata.write_text(json.dumps(config, indent=2))

    # Only a final line without a newline can be an interrupted append.
    completed = 0
    with path.open("a+b") as f:
        f.seek(0)
        while True:
            start = f.tell()
            line = f.readline()
            if not line:
                break
            if not line.endswith(b"\n"):
                f.truncate(start)
                break
            row = json.loads(line)
            if completed >= len(tickets) or row["ticket_id"] != tickets[completed]["ticket_id"]:
                raise ValueError("Checkpoint does not match the ticket order")
            completed += 1
    return completed


def run_batch(agent, tickets, path, config):
    completed = read_checkpoint(path, config, tickets)
    with path.open("a", encoding="utf-8") as f:
        for index, ticket in enumerate(tickets[completed:], completed + 1):
            # Never pass the held-out labels to the predictor.
            request = {key: ticket[key] for key in ("ticket_id", "text", "language")}
            started = time.perf_counter()
            try:
                result = agent.triage(request)
                result["status"] = "ok"
            except Exception as error:
                result = {"status": "error", "error_type": type(error).__name__, "error": str(error)[:250]}
            result["ticket_id"] = ticket["ticket_id"]
            result["latency_ms"] = round((time.perf_counter() - started) * 1000, 3)
            f.write(json.dumps(result, ensure_ascii=False, allow_nan=False) + "\n")
            f.flush()
            os.fsync(f.fileno())
            if index % 100 == 0 or index == len(tickets):
                print(f"Processed {index} out of {len(tickets)}", flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input_csv", default=DEFAULT_CSV)
    parser.add_argument("--method", choices=["majority", "tfidf", "balanced", "llm"], default="tfidf")
    parser.add_argument("--split", choices=["dev", "test"], default="dev")
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--limit", type=int)
    parser.add_argument("--output", type=Path)
    parser.add_argument("--model_path", default="./models/Qwen3-1.7B")
    parser.add_argument("--thinking", action="store_true")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--rag", action="store_true", help="Legacy Chroma retrieval")
    mode.add_argument("--retrieval", choices=["tfidf", "bm25", "dense", "hybrid"])
    parser.add_argument("--candidates", type=int, default=10)
    parser.add_argument("--reranker")
    parser.add_argument("--min_score", type=float)
    parser.add_argument("--rrf_k", type=int, default=60)
    parser.add_argument("--embedding_model")
    parser.add_argument("--history_size", type=int)
    parser.add_argument("--rag_top_k", type=int, default=3)
    args = parser.parse_args()
    if args.method != "llm" and (args.rag or args.thinking or args.retrieval):
        parser.error("Retrieval and thinking require --method llm")
    if (args.reranker or args.min_score is not None) and not args.retrieval:
        parser.error("Use --retrieval for reranking or filtering")
    if args.retrieval and not 1 <= args.rag_top_k <= args.candidates:
        parser.error("Choose 1 <= rag_top_k <= candidates")
    if args.rag:
        args.embedding_model = args.embedding_model or "./models/Qwen3-Embedding-0.6B"
        if args.history_size is None:
            args.history_size = 5000
    elif args.retrieval in ("dense", "hybrid"):
        args.embedding_model = args.embedding_model or "models/tiny"
    dataset = TicketDataset(args.input_csv)
    splits = split_tickets(dataset.load_ticket(include_history=True), args.seed)
    if args.limit is not None and not 1 <= args.limit <= len(splits[args.split]):
        parser.error("Choose a positive --limit within the evaluation split")
    tickets = splits[args.split][:args.limit]
    output = args.output or Path(f"runs/{args.method}_{args.split}.jsonl")
    if output.suffix != ".jsonl":
        parser.error("Output must be a .jsonl file")
    files = ["ticket_data.py", "baseline.py", "main.py"]
    if args.method == "llm":
        files.extend(["triage_langgraph.py", "prompt.py", "local_model.py"])
    config = {k: v for k, v in vars(args).items() if k not in ["output", "input_csv"]}
    if args.retrieval:
        from retrieval import cache_key
        files.extend(["retrieval.py", "tiny_retrieval.py", "lite_models.py"])
        for key in ["embedding_model", "reranker"]:
            if config[key]:
                config[key + "_sha256"] = cache_key([], config[key])
    config["dataset_sha256"] = dataset.fingerprint()
    config["code_sha256"] = hashlib.sha256(b"".join(Path(f).read_bytes() for f in files)).hexdigest()
    if read_checkpoint(output, config, tickets) < len(tickets):
        if args.method == "llm":
            from triage_langgraph import build_local_agent
            agent = build_local_agent(args, splits["train"])
        else:
            agent = Baseline(splits["train"], args.method, args.seed)
        run_batch(agent, tickets, output, config)
    metrics = evaluate_file(args.input_csv, output)
    for key in ["queue", "priority", "type"]:
        print(key, "accuracy", round(metrics[key]["accuracy"], 4), "macro F1", round(metrics[key]["macro_f1"], 4))
    print("High recall", metrics["high_recall"], metrics["status_counts"])


if __name__ == "__main__":
    main()
