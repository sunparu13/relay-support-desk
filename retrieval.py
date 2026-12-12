"""Diagnostic retrieval for historical examples. Only index training tickets."""
import hashlib
import re
import tempfile
from pathlib import Path

import numpy as np
from langchain_core.documents import Document
from sklearn.preprocessing import normalize
from sklearn.feature_extraction.text import CountVectorizer, TfidfTransformer


def query_text(text):
    return re.sub(r"(?m)^(Subject|Body):\s*", "", text).strip()


class LexicalRetriever:
    def __init__(self, train, method="bm25", count=20):
        if method not in ("bm25", "tfidf") or count < 1:
            raise ValueError("Check retrieval method and candidate count")
        self.train = train
        self.method = method
        self.count = count
        self.vectorizer = CountVectorizer()
        terms = self.vectorizer.fit_transform(query_text(t["text"]) for t in train)
        if method == "tfidf":
            self.transformer = TfidfTransformer(sublinear_tf=True)
            self.matrix = self.transformer.fit_transform(terms)
        else:
            # Positive BM25 IDF. Query terms have binary weights.
            k1, b = 1.2, 0.75
            length = np.asarray(terms.sum(axis=1)).ravel()
            penalty = k1 * (1 - b + b * length / length.mean())
            df = np.asarray((terms > 0).sum(axis=0)).ravel()
            idf = np.log1p((len(train) - df + 0.5) / (df + 0.5))
            self.matrix = terms.astype(float).tocsr()
            values = self.matrix.data
            values *= (k1 + 1) / (values + np.repeat(penalty, np.diff(self.matrix.indptr)))
            values *= idf[self.matrix.indices]

    def invoke(self, text):
        query = self.vectorizer.transform([query_text(text)])
        if self.method == "tfidf":
            query = self.transformer.transform(query)
        else:
            query.data.fill(1)
        scores = (self.matrix @ query.T).toarray().ravel()
        indices = np.argsort(-scores, kind="stable")[:self.count]
        documents = []
        for i in indices:
            if scores[i] <= 0:
                break
            ticket = self.train[i]
            metadata = {k: ticket[k] for k in ("ticket_id", "queue", "priority", "type", "language") if k in ticket}
            metadata["retrieval_score"] = float(scores[i])
            documents.append(Document(page_content=ticket["text"], metadata=metadata))
        return documents


def load_encoder(path, pair=False, train=None):
    root = Path(path)
    if (root / "tiny.pt").exists():
        from tiny_retrieval import TinyModel
        return TinyModel(path, train)
    from lite_models import OnnxModel, QUANTIZED_GRAPH, STATIC_GRAPH
    if (root / QUANTIZED_GRAPH).exists() or (root / STATIC_GRAPH).exists():
        return OnnxModel(path)
    if not root.is_dir():
        raise FileNotFoundError(f"Missing model {path}. Run tiny_retrieval.py or lite_models.py first.")
    from sentence_transformers import CrossEncoder, SentenceTransformer
    model = CrossEncoder if pair else SentenceTransformer
    return model(str(root), local_files_only=True)


def cache_key(train, model_path):
    """Fingerprint text order and weight files. Reuse an index only for identical inputs."""
    key = hashlib.sha256(b"normalized-ticket-v1")
    root = Path(model_path)
    for path in sorted(root.rglob("*")):
        if path.is_file() and ".cache" not in path.relative_to(root).parts:
            key.update(str(path.relative_to(root)).encode())
            with path.open("rb") as f:
                key.update(hashlib.file_digest(f, "sha256").digest())
    for ticket in train:
        key.update(f"{ticket['ticket_id']}\0{ticket['text']}\0".encode())
    return key.hexdigest()


class DenseRetriever:
    """Normalized full-ticket embeddings and an exact cosine scan over a small corpus."""
    def __init__(self, train, encoder, count=10, cache=None):
        self.train = train
        self.encoder = encoder
        self.count = count
        if cache and cache.exists():
            self.matrix = np.load(cache, allow_pickle=False)
        else:
            blocks = []
            for start in range(0, len(train), 32):
                texts = [query_text(t["text"]) for t in train[start:start + 32]]
                blocks.append(np.asarray(encoder.encode(texts), dtype=np.float32))
            self.matrix = normalize(np.vstack(blocks))
            if cache:
                cache.parent.mkdir(parents=True, exist_ok=True)
                with tempfile.NamedTemporaryFile(dir=cache.parent, delete=False) as f:
                    temporary = Path(f.name)
                    np.save(f, self.matrix)
                temporary.replace(cache)
        if self.matrix.ndim != 2 or self.matrix.shape[0] != len(train):
            raise ValueError("Embedding count does not match training tickets")

    def invoke(self, text):
        text = query_text(text)
        if not text:
            return []
        encode = getattr(self.encoder, "encode_query", self.encoder.encode)
        query = normalize(np.asarray(encode([text]), dtype=np.float32))[0]
        scores = self.matrix @ query
        documents = []
        for i in np.argsort(-scores, kind="stable")[:self.count]:
            if scores[i] <= 0:
                break
            ticket = self.train[i]
            metadata = {k: ticket[k] for k in ("ticket_id", "queue", "priority", "type", "language") if k in ticket}
            metadata["retrieval_score"] = float(scores[i])
            documents.append(Document(page_content=ticket["text"], metadata=metadata))
        return documents


class HybridRetriever:
    """Reciprocal rank fusion over unique lexical and dense hits."""
    def __init__(self, lexical, dense, count=10, rrf_k=60):
        if rrf_k < 1:
            raise ValueError("RRF constant must be positive")
        self.lexical = lexical
        self.dense = dense
        self.count = count
        self.rrf_k = rrf_k

    def invoke(self, text):
        combined = {}
        for source, retriever in [("bm25", self.lexical), ("dense", self.dense)]:
            seen = set()
            for doc in retriever.invoke(text):
                ticket_id = doc.metadata["ticket_id"]
                if ticket_id in seen:
                    continue
                seen.add(ticket_id)
                if ticket_id not in combined:
                    meta = {**doc.metadata, "retrieval_score": 0.0}
                    combined[ticket_id] = Document(page_content=doc.page_content, metadata=meta)
                metadata = combined[ticket_id].metadata
                metadata[source + "_rank"] = len(seen)
                metadata[source + "_score"] = doc.metadata["retrieval_score"]
                metadata["retrieval_score"] += 1 / (self.rrf_k + len(seen))
        ranked = sorted(combined.values(), key=lambda d: (-d.metadata["retrieval_score"], d.metadata["ticket_id"]))
        return ranked[:self.count]


class RankedRetriever:
    """Deduplicate, rerank, filter, then let the consumer take up to k hits."""
    def __init__(self, retriever, count=10, reranker=None, min_score=None):
        if min_score is not None and not np.isfinite(min_score):
            raise ValueError("Invalid relevance threshold")
        if min_score is not None and isinstance(retriever, HybridRetriever) and reranker is None:
            raise ValueError("Use a reranker for hybrid thresholds. RRF measures rank, not relevance.")
        self.retriever = retriever
        self.count = count
        self.reranker = reranker
        self.min_score = min_score

    def rank(self, text):
        candidates = {}
        for doc in self.retriever.invoke(text):
            candidates.setdefault(doc.metadata["ticket_id"], doc)
            if len(candidates) == self.count:
                break
        docs = list(candidates.values())
        if self.reranker and docs:
            pairs = [(query_text(text), query_text(d.page_content)) for d in docs]
            scores = self.reranker.predict(pairs)
            ranked = []
            for doc, score in zip(docs, scores, strict=True):
                value = float(score)
                if not np.isfinite(value):
                    raise ValueError("Invalid reranker score")
                metadata = {**doc.metadata, "rerank_score": value}
                ranked.append(Document(page_content=doc.page_content, metadata=metadata))
            docs = sorted(ranked, key=lambda doc: doc.metadata["rerank_score"], reverse=True)
        return docs

    def invoke(self, text):
        docs = self.rank(text)
        if self.min_score is None:
            return docs
        key = "rerank_score" if self.reranker else "retrieval_score"
        return [doc for doc in docs if doc.metadata[key] >= self.min_score]


def build_retriever(train, method, count, reranker=None, embedding_model=None, min_score=None, rrf_k=60,
                    *, knowledge_base=False):
    # The ticket split guard is for evaluation. Operator-authored KB articles are a separate corpus.
    training_split = None if knowledge_base else train
    if count < 1:
        raise ValueError("Candidate count must be positive")
    if method in ("dense", "hybrid"):
        if not embedding_model:
            raise ValueError("Dense and hybrid retrieval require --embedding_model")
        encoder = load_encoder(embedding_model, train=training_split)
        cache = Path(".cache/retrieval") / (cache_key(train, embedding_model) + ".npy")
        retriever = DenseRetriever(train, encoder, count, cache)
        if method == "hybrid":
            lexical = LexicalRetriever(train, "bm25", count)
            retriever = HybridRetriever(lexical, retriever, count, rrf_k)
    else:
        retriever = LexicalRetriever(train, method, count)
    scorer = None
    if reranker:
        if method in ("dense", "hybrid") and reranker == embedding_model and (Path(reranker) / "tiny.pt").exists():
            scorer = encoder
        else:
            scorer = load_encoder(reranker, pair=True, train=training_split)
    return RankedRetriever(retriever, count, scorer, min_score)
