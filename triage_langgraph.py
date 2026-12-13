import json
import time
from typing import TypedDict

from langgraph.graph import END, START, StateGraph
from pydantic import BaseModel, ConfigDict, Field

from monitoring import call_model
from prompt import CLASSIFICATION_PROMPT, RESOLUTION_PROMPT
from support_tools import (attempted_steps, error_codes, find_active_incidents, match_incident_code,
                           matches_symptoms, search_approved_kb, topics_for)
from ticket_data import LABELS


class Assessment(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    queue: str
    priority: str
    type: str
    reason: str = Field(min_length=1, max_length=500)


class TicketTriageAgent:
    """Only predict historical labels here. Approval is an execution decision."""

    def __init__(self, llm, retriever=None, rag_top_k=3, seed=None):
        self.llm = llm
        self.retriever = retriever
        self.rag_top_k = rag_top_k
        self.seed = seed

    def retrieve_history(self, ticket):
        history = {}
        for chunk in self.retriever.invoke(ticket["text"]):
            ticket_id = chunk.metadata["ticket_id"]
            if ticket_id == ticket["ticket_id"] or ticket_id in history:
                continue
            keys = ("ticket_id", "queue", "priority", "type", "language")
            labels = {key: chunk.metadata[key] for key in keys if key in chunk.metadata}
            history[ticket_id] = {"text": chunk.page_content, **labels}
            if len(history) == self.rag_top_k:
                break
        return list(history.values())

    def triage(self, ticket):
        if not ticket["text"].strip():
            raise ValueError("Empty ticket")
        if self.seed is not None:
            from transformers import set_seed
            set_seed(self.seed + ticket["ticket_id"])
        history = self.retrieve_history(ticket) if self.retriever else []
        content = {"history": history, "current_ticket": ticket["text"]}
        data = call_model(ticket, "classification", self.llm.generate_json, [
            {"role": "system", "content": CLASSIFICATION_PROMPT},
            {"role": "user", "content": json.dumps(content, ensure_ascii=False)},
        ])
        result = Assessment.model_validate(data).model_dump()
        for key, labels in LABELS.items():
            if result[key] not in labels:
                raise ValueError(f"Invalid {key}")
        result["retrieved_ticket_ids"] = [t["ticket_id"] for t in history]
        return result


def build_local_agent(args, train):
    from local_model import LocalLLM, TicketHistoryRAG
    retriever = None
    if args.retrieval:
        from retrieval import build_retriever
        if args.history_size is not None and not 1 <= args.history_size <= len(train):
            raise ValueError("Check history size")
        retriever = build_retriever(train[:args.history_size], args.retrieval, args.candidates, args.reranker,
                                    args.embedding_model, args.min_score, args.rrf_k)
    elif args.rag:
        if not 1 <= args.history_size <= len(train) or args.rag_top_k < 1:
            raise ValueError("Check history size and top k")
        rag = TicketHistoryRAG()
        documents = rag.prepare_history_documents(train, set(), args.history_size, args.seed)
        retriever = rag.build_retriever(documents, args.embedding_model, args.rag_top_k)
    return TicketTriageAgent(LocalLLM(args.model_path, args.thinking), retriever, args.rag_top_k, args.seed)


class ResolutionState(TypedDict):
    ticket: dict
    assessment: dict
    observations: dict
    trace: list
    step: str
    reason: str


TOPIC_QUEUES = {
    "login": "Technical Support",
    "billing": "Billing and Payments",
    "product": "Product Support",
    "availability": "Service Outages and Maintenance",
}


class ResolutionAgent:
    """Bounded investigation. The graph proposes an action, never writes it."""

    def __init__(self, classifier=None, planner=None, grafana=None, knowledge_index=None):
        self.store = None
        self.grafana = grafana
        self.knowledge_index = knowledge_index
        self.classifier = classifier
        self.planner = planner
        self.graph = self.build_graph()

    def assess(self, state):
        ticket = state["ticket"]
        text = ticket["text"].casefold()
        topics = topics_for(text) or ["other"]
        topic = topics[0]
        if self.classifier:
            result = self.classifier.triage(ticket)
        else:
            result = {"queue": TOPIC_QUEUES.get(topic, "Customer Service"),
                      "priority": "high" if topic == "availability" else "medium",
                      "type": "Incident" if topic in ("login", "availability") else "Request"}
        if topic == "other" and self.classifier:
            topic = {"Billing and Payments": "billing", "Product Support": "product",
                     "Service Outages and Maintenance": "availability"}.get(result["queue"], "other")
            topics = [topic]
        revision = 0
        if self.store and ticket.get("service"):
            revision = self.store.catalog_version(ticket["service"], topic)
        return {"assessment": result, "observations": {"topic": topic, "topics": topics,
                                                       "scope": {"topic": topic, "revision": revision},
                                                       "attempted": attempted_steps(text)}}

    def choose_next(self, state):
        try:
            return self.decide(state)
        except Exception as error:
            failure = ValueError("Planning failed")
            failure.trace = state["trace"]
            raise failure from error

    def decide(self, state):
        observations = state["observations"]
        ticket = state["ticket"]
        topic = observations["topic"]
        if not ticket.get("service"):
            if not {"login", "availability"}.intersection(observations["topics"]):
                return {"step": "handoff", "reason": "No product selected. Review the suggested team."}
            question = "Which service is affected?"
            if ticket.get("language") == "de":
                question = "Bei welchem Dienst tritt das Problem auf?"
            return {"step": "ask_customer", "reason": question}

        reads = ["find_active_incidents", "search_approved_kb"]
        codes = error_codes(ticket["text"])
        if len(codes) == 1 and topic == "availability":
            reads.append("count_related_reports")
        if self.grafana:
            reads.append("query_prometheus")
        allowed = [name for name in reads if name not in observations]
        status = observations.get("find_active_incidents")
        article = observations.get("search_approved_kb")
        mixed = len(observations["topics"]) > 1
        # One ticket supports one write. Never silently close a second issue.
        if not mixed and status:
            if status.get("requires_code") and "match_incident_code" not in observations:
                allowed.insert(0, "match_incident_code")
            elif observations.get("match_incident_code", status)["incident"]:
                if matches_symptoms(topic, ticket["text"]):
                    allowed.append("link_incident")
            elif not status.get("count") and article and (article["id"] or topic == "login"):
                allowed.append("assign_ticket")
        allowed.append("handoff")

        if self.planner:
            context = {"ticket": {k: v for k, v in ticket.items() if k != "model_calls"}, "assessment": state["assessment"],
                       "observations": observations, "allowed_steps": allowed}
            messages = [{"role": "system", "content": RESOLUTION_PROMPT},
                        {"role": "user", "content": json.dumps(context, ensure_ascii=False)}]
            if callable(getattr(type(self.planner), "choose_tool", None)):
                choice = call_model(ticket, "planning", self.planner.choose_tool, messages, allowed)
            else:
                messages[0]["content"] += "Return JSON with exactly step and reason."
                choice = call_model(ticket, "planning", self.planner.generate_json, messages)
            if choice.get("step") not in allowed or not isinstance(choice.get("reason"), str) or not choice["reason"].strip():
                raise ValueError("Invalid next step")
            return {"step": choice["step"], "reason": choice["reason"][:400]}

        if status is None:
            return {"step": "find_active_incidents", "reason": "Check the incident register."}
        if "match_incident_code" in allowed:
            return {"step": "match_incident_code", "reason": "Check the reported error against active incident codes."}
        if "count_related_reports" in allowed:
            return {"step": "count_related_reports", "reason": "Check other reports with the same service and code."}
        if self.grafana and "query_prometheus" in allowed:
            return {"step": "query_prometheus", "reason": "Show the reviewer current service backlog."}
        if "link_incident" in allowed:
            return {"step": "link_incident", "reason": "One active incident matches this service and topic. Verify the symptoms."}
        if not article:
            return {"step": "search_approved_kb", "reason": "Look up approved guidance."}
        if mixed:
            return {"step": "handoff", "reason": "Multiple issues require separate review."}
        if "assign_ticket" not in allowed:
            return {"step": "handoff", "reason": "No unique incident or actionable match. Review the suggested team."}
        steps = article["steps"]
        remaining = [s for s in steps if s.casefold() not in observations["attempted"]]
        if not steps:
            reason = "No matching incident or approved guide. Request team investigation."
        elif remaining:
            reason = "Steps to verify with support — " + ", ".join(remaining)
        else:
            reason = "All documented steps have been tried. Do not repeat them."
        return {"step": "assign_ticket", "reason": reason}

    def call_tool(self, state):
        step = state["step"]
        ticket = state["ticket"]
        service = ticket["service"]
        topics = state["observations"]["topics"]
        entry = {"tool": step, "reason": state["reason"], "transport": "mcp" if step == "query_prometheus" else "local"}
        started = time.perf_counter()
        try:
            if step == "match_incident_code":
                result = match_incident_code(self.store, service, topics[0], ticket["text"])
            elif step == "count_related_reports":
                result = self.store.related_reports(service, error_codes(ticket["text"])[0], ticket["ticket_id"])
            elif step == "query_prometheus":
                result = self.grafana.backlog(service)
            elif step == "find_active_incidents":
                results = [find_active_incidents(self.store, service, topic) for topic in topics]
                result = results[0] if len(results) == 1 else {
                    "service": service, "incident": None, "count": sum(r["count"] for r in results),
                    "by_topic": dict(zip(topics, results))}
            else:
                results = [search_approved_kb(self.store, service, topic, ticket["text"], self.knowledge_index)
                           for topic in topics]
                result = results[0] if len(results) == 1 else {
                    "service": service, "hits": [hit for row in results for hit in row["hits"]]}
        except Exception as error:
            entry["result"] = {"status": "unavailable", "error": type(error).__name__}
            failure = RuntimeError("Tool failure")
            failure.trace = state["trace"] + [entry]
            raise failure from error
        finally:
            entry["latency_ms"] = round(1000 * (time.perf_counter() - started), 2)
        entry["result"] = result
        return {"trace": state["trace"] + [entry], "observations": {**state["observations"], step: result}}

    def build_graph(self):
        graph = StateGraph(ResolutionState)
        graph.add_node("assess", self.assess)
        graph.add_node("decide", self.choose_next)
        graph.add_node("observe", self.call_tool)
        graph.add_edge(START, "assess")
        graph.add_edge("assess", "decide")
        graph.add_conditional_edges("decide", self.route, {"tool": "observe", "stop": END})
        graph.add_edge("observe", "decide")
        return graph.compile()

    def route(self, state):
        if state["step"] in ("find_active_incidents", "match_incident_code", "search_approved_kb", "query_prometheus", "count_related_reports"):
            return "tool"
        return "stop"

    def investigate(self, ticket):
        return self.graph.invoke({"ticket": ticket, "trace": []}, {"recursion_limit": 16})
