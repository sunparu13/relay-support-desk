"""Read-only investigation tools. Only operators can publish catalog records."""
import math
import os
import re
from collections import Counter
from threading import Lock
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

SERVICES = list(dict.fromkeys(s.strip() for s in os.getenv("DESK_SERVICES", "Workspace,Analytics").split(",")
                             if s.strip()))
if not SERVICES or any(not re.fullmatch(r"[\w .-]{1,60}", name) for name in SERVICES):
    raise ValueError("Check DESK_SERVICES")

Topic = Literal["login", "billing", "availability", "product", "other"]


class Record(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    id: str = Field(pattern=r"^[a-zA-Z0-9._-]{1,80}$")
    service: str
    topic: Topic

    @field_validator("service")
    @classmethod
    def validate_service(cls, value):
        if value not in SERVICES:
            raise ValueError("Unknown service")
        return value


class Incident(Record):
    error_code: str | None = Field(default=None, pattern=r"^[A-Za-z0-9_-]{2,40}$")
    summary: str = Field(min_length=1, max_length=400)
    state: Literal["Investigating", "Identified", "Monitoring", "Resolved"] = "Investigating"


class Article(Record):
    title: str = Field(min_length=1, max_length=300)
    steps: list[Annotated[str, Field(min_length=1, max_length=500)]] = Field(min_length=1, max_length=20)
    approved: bool = False


def topics_for(text):
    topics = ["login"] if has_open_login_issue(text) else []
    patterns = {
        "billing": r"bill\w*|invoice\w*|charg(?:e|ed|es)|refund\w*|rechnung\w*|zahlung\w*|erstattung\w*",
        "availability": r"(?:csv )?export (?:fails|failed|stopped working)|outage|unavailable|downtime|offline|ausfall|nicht erreichbar|(?:is|are) (?:completely )?down",
        "product": r"feature\w*|funktion(?:en)?",
    }
    for topic, pattern in patterns.items():
        if re.search(r"\b(?:" + pattern + r")\b", text, re.I):
            topics.append(topic)
    return topics


def error_codes(text):
    """Only structured product codes, never free-text snippets."""
    return sorted(set(re.findall(r"(?<![\w-])[A-Z]{2,8}-[0-9]{3,6}(?![\w-])", text.upper())))


def find_active_incidents(store, service, topic):
    rows = store.records("incident", service, topic)
    active = [r for r in rows if r["state"] != "Resolved"]
    return {"service": service, "topic": topic, "count": len(active),
            "requires_code": any(r.get("error_code") for r in active),
            "incident": active[0] if len(active) == 1 else None}


def match_incident_code(store, service, topic, text):
    """Match only exact error codes within the original service and topic."""
    active = [r for r in store.records("incident", service, topic) if r["state"] != "Resolved"]
    codes = set(re.findall(r"[\w-]+", text.casefold()))
    matches = [r for r in active if r.get("error_code") and r["error_code"].casefold() in codes]
    unique = len(matches) == 1 and all(r.get("error_code") for r in active)
    return {"count": len(matches), "incident": matches[0] if unique else None}


def terms(text):
    return re.findall(r"\b\w{2,}\b", text.casefold())


class KnowledgeIndex:
    """Reuse the local evaluation retriever for published documents in one scope."""
    def __init__(self, method, embedding, reranker=None, minimum=None):
        if method not in ("hybrid", "dense", "tfidf", "bm25"):
            raise ValueError("Check KB_RETRIEVAL")
        if method in ("dense", "hybrid") and not embedding:
            raise ValueError("Set KB_EMBEDDING for dense or hybrid knowledge search")
        if method == "hybrid" and minimum is not None and not reranker:
            raise ValueError("Hybrid thresholds require KB_RERANKER")
        self.method = method
        self.embedding = embedding
        self.reranker = reranker
        self.minimum = minimum
        self.lock = Lock()
        self.indexes = {}

    def search(self, service, topic, rows, text):
        from retrieval import build_retriever
        if not rows:
            return []
        scope = (service, topic)
        records = {row["id"]: row for row in rows}
        documents = [{"ticket_id": row["id"], "text": "\n".join([row["title"], *row["steps"]])}
                     for row in rows]
        revision = [(row["id"], row["revision"]) for row in rows]
        with self.lock:
            current, retriever = self.indexes.get(scope, (None, None))
            if current != revision:
                retriever = build_retriever(documents, self.method, 10, self.reranker, self.embedding,
                                            self.minimum, knowledge_base=True)
                self.indexes[scope] = (revision, retriever)
            hits = retriever.invoke(text)[:3]
        results = []
        for hit in hits:
            meta = hit.metadata
            results.append({**records[meta["ticket_id"]], "score": meta.get("rerank_score", meta["retrieval_score"]),
                            "method": self.method + (" + rerank" if self.reranker else "")})
        return results


def search_approved_kb(store, service, topic, text, index=None):
    """BM25 on service/topic-scoped published guides. Keep hosted imports lightweight."""
    rows = [r for r in store.records("article", service, topic) if r["approved"]]
    hits = index.search(service, topic, rows, text) if index else rank_articles(rows, text)
    return {"service": service, "hits": hits[:3], "id": hits[0]["id"] if hits else None,
            "steps": hits[0]["steps"] if hits else []}


def rank_articles(rows, text):
    docs = [Counter(terms(" ".join([r["title"], *r["steps"]]))) for r in rows]
    query = set(terms(text)) - set("subject body the and for with ich die der und das my not can".split())
    average = sum(d.total() for d in docs) / len(docs) if docs else 0
    df = Counter(word for d in docs for word in d)
    hits = []
    for row, doc in zip(rows, docs):
        overlap = query.intersection(doc)
        # A category mentioned only in the instructions is weak evidence.
        if not overlap or (overlap == {row["topic"]} and row["topic"] not in terms(row["title"])):
            continue
        score = 0
        for word in overlap:
            idf = math.log1p((len(rows) - df[word] + 0.5) / (df[word] + 0.5))
            score += idf * doc[word] * 2.2 / (doc[word] + 1.2 * (0.25 + 0.75 * doc.total() / average))
        if score > 0:
            hits.append({**row, "score": round(score, 5)})
    return sorted(hits, key=lambda hit: (-hit["score"], hit["id"]))


def attempted_steps(text):
    text = text.casefold()
    attempts = []
    if any(phrase in text for phrase in ("clearing their browser cache", "cleared the cache",
                                         "cleared my cache", "cache gelöscht", "cache geleert")):
        attempts.append("clear cache")
    if any(phrase in text for phrase in ("resetting their password", "reset my password",
                                         "reset the password", "passwort zurückgesetzt")):
        attempts.append("reset password")
    return attempts


LOGIN_RESOLVED = re.compile(
    r"\b(?:(?:login|sign[- ]in) (?:works (?:now|again)|is (?:fixed|working|resolved))|"
    r"i can (?:now (?:sign in|log in)|(?:sign in|log in) (?:now|again))|"
    r"(?:anmeldung|login) (?:funktioniert wieder|ist wieder möglich)|"
    r"ich kann mich wieder anmelden)\b", re.I)


def has_open_login_issue(text):
    """Ignore explicitly resolved or negated mentions before triggering incident checks."""
    text = LOGIN_RESOLVED.sub("", text.casefold())
    text = re.sub(r"\b(?:not (?:a |an )?|no )(?:login|sign[- ]in) (?:issue|problem)s?\b", "", text)
    text = re.sub(r"\bkein(?:e)? (?:anmelde|login)[- ]?problem(?:e)?\b", "", text)
    return bool(re.search(r"\b(login|log in|sign[- ]in|anmeld\w*|einloggen)\b", text))


def current_request(ticket):
    """Keep the original report for follow-ups, drop a superseded login problem."""
    reply = ticket.get("customer_message", "")
    if not reply:
        return ticket["subject"], ticket["body"]
    if LOGIN_RESOLVED.search(reply) and topics_for(ticket["subject"] + " " + ticket["body"]) == ["login"]:
        return "Customer update", reply
    return ticket["subject"], ticket["body"] + "\nCustomer update: " + reply


def matches_symptoms(topic, text):
    """A topic mention alone cannot justify an incident link."""
    if topic not in topics_for(text):
        return False
    if topic == "login":
        if LOGIN_RESOLVED.search(text) or re.search(r"\b(i can (?:sign in|log in)|change my (?:login|user) ?name)\b", text, re.I):
            return False
        return bool(re.search(
            r"\b(fail\w*|cannot|can't|unable|unsuccessful|broken|error|locked|issues?|problems?|"
            r"nicht|fehl\w*|fehler\w*|gesperrt|anmeldeprobleme?)\b", text, re.I))
    if topic == "availability":
        return not re.search(r"\b(no outage|kein ausfall|not offline|not unavailable)\b", text, re.I)
    return False
