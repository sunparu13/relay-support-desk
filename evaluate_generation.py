"""Generate and inspect model outputs on fixed diagnostic tickets and sandbox cases."""
import argparse
import json
import os
from pathlib import Path

from evaluate_resolution import CASES, load_cases, replay
from triage_langgraph import ResolutionAgent, TicketTriageAgent

TRIAGE_CASES = CASES.with_name("triage.json")


class RecordedModel:
    """Save parsed decisions and explanations, without credentials or chain of thought."""

    def __init__(self, model):
        self.model = model
        self.calls = []

    def generate_json(self, messages):
        try:
            result = self.model.generate_json(messages)
        except Exception as error:
            self.calls.append({"error": type(error).__name__})
            raise
        self.calls.append(result)
        return result


def generate(model, name, output, triage_cases=TRIAGE_CASES, resolution_cases=CASES,
             retriever=None, top_k=3):
    output = Path(output)
    output.parent.mkdir(exist_ok=True, parents=True)
    inputs = json.loads(Path(triage_cases).read_text(encoding="utf-8"))
    scenarios = load_cases(resolution_cases, "all")
    if not inputs or len({t["ticket_id"] for t in inputs}) != len(inputs):
        raise ValueError("Provide a non-empty list of unique triage examples")
    recorder = RecordedModel(model)
    classifier = TicketTriageAgent(recorder, retriever, top_k)
    # Only the historical triage examples have a leakage-controlled train/dev split.
    if callable(getattr(type(model), "choose_tool", None)):
        class RecordedPlanner:
            def choose_tool(self, messages, allowed):
                choice = model.choose_tool(messages, allowed)
                recorder.calls.append(choice)
                return choice
        planner = RecordedPlanner()
    else:
        planner = recorder
    agent = ResolutionAgent(TicketTriageAgent(recorder), planner)
    rows = []
    with output.with_suffix(".jsonl").open("w", encoding="utf-8") as log:
        def save(row):
            row["generations"] = recorder.calls
            recorder.calls = []
            rows.append(row)
            log.write(json.dumps(row, ensure_ascii=False) + "\n")
            log.flush()
            os.fsync(log.fileno())
            print(row["case"], row["generations"], flush=True)

        for item in inputs:
            request = {key: item[key] for key in ["ticket_id", "text", "language"]}
            row = {"suite": "triage", "group": item["group"], "case": str(request["ticket_id"]),
                   "input": request, "reference": item["reference"]}
            try:
                prediction = classifier.triage(request)
                row["prediction"] = prediction
            except Exception as error:
                row["error"] = type(error).__name__
                prediction = {}
            row["agreement"] = {key: prediction.get(key) == item["reference"][key]
                                for key in ("queue", "priority", "type")}
            save(row)

        def save_scenario(row):
            save({"suite": "resolution", **row})
        report = replay(agent, scenarios, save_scenario)

    classification = rows[:len(inputs)]
    summary = {"model": name, "triage_count": len(inputs),
               "invalid_outputs": sum("error" in row for row in classification),
               "resolution": report["summary"]}
    summary["historical_agreement"] = {
        key: sum(r["agreement"][key] for r in classification) / len(inputs)
        for key in ("queue", "priority", "type")
    }
    output.write_text(json.dumps({"summary": summary, "cases": rows}, indent=2, ensure_ascii=False),
                      encoding="utf-8")
    return summary


def check_summary(summary):
    replay_stats = summary["resolution"]
    if summary["invalid_outputs"] or replay_stats["trajectory_failures"] or replay_stats["success"] != replay_stats["count"]:
        raise AssertionError(f"Inspect generation report: {summary}")


def run_model(path, output, thinking=False, triage_cases=TRIAGE_CASES, cases=CASES,
              retrieval=None, candidates=10, top_k=3, reranker=None, embedding_model="models/tiny",
              min_score=None, rrf_k=60):
    if path:
        from local_model import LocalLLM
        model = LocalLLM(path, thinking=thinking)
        name = Path(path).name + (" (thinking)" if thinking else "")
    else:
        from chat_model import ChatModel
        model = ChatModel()
        name = model.model
    retriever = None
    if retrieval:
        from retrieval import build_retriever
        from ticket_data import TicketDataset, split_tickets
        splits = split_tickets(TicketDataset().load_ticket(include_history=True))
        dev = {t["ticket_id"]: t["text"] for t in splits["dev"]}
        for case in json.loads(Path(triage_cases).read_text(encoding="utf-8")):
            if dev.get(case["ticket_id"]) != case["text"]:
                raise ValueError("Retrieval comparison requires exact development tickets")
        retriever = build_retriever(splits["train"], retrieval, candidates, reranker, embedding_model, min_score, rrf_k)
        name += f" / {retrieval} candidates={candidates} k={top_k} reranker={reranker} min_score={min_score}"
        if retrieval in ("dense", "hybrid"):
            name += f" embedding={embedding_model} rrf_k={rrf_k}"
    return generate(model, name, output, triage_cases, cases, retriever, top_k)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--model_path")
    source.add_argument("--chat", action="store_true", help="Use Gemini or a configured chat endpoint")
    parser.add_argument("--thinking", action="store_true")
    parser.add_argument("--retrieval", choices=["tfidf", "bm25", "dense", "hybrid"])
    parser.add_argument("--candidates", type=int, default=10)
    parser.add_argument("--top_k", type=int, default=3)
    parser.add_argument("--reranker", help="Path to a local cross-encoder")
    parser.add_argument("--embedding_model", default="models/tiny")
    parser.add_argument("--min_score", type=float)
    parser.add_argument("--rrf_k", type=int, default=60)
    parser.add_argument("--triage_cases", type=Path, default=TRIAGE_CASES)
    parser.add_argument("--cases", type=Path, default=CASES)
    parser.add_argument("--output", type=Path, default=Path("runs/generation.json"))
    args = parser.parse_args()
    if args.output.suffix != ".json" or args.thinking and not args.model_path:
        parser.error("Use a .json output and enable thinking only for a local model")
    if not 1 <= args.top_k <= args.candidates or ((args.reranker or args.min_score is not None) and not args.retrieval):
        parser.error("Use 1 <= top_k <= candidates and provide --retrieval for reranking")
    summary = run_model(args.model_path, args.output, args.thinking, args.triage_cases, args.cases,
                        args.retrieval, args.candidates, args.top_k, args.reranker, args.embedding_model,
                        args.min_score, args.rrf_k)
    print(summary)
    check_summary(summary)
