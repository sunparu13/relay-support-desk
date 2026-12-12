import unittest
from importlib.util import find_spec
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock

import numpy as np
from langchain_core.documents import Document

from evaluate_retrieval import metrics, rank_examples
from lite_models import OnnxModel
from retrieval import DenseRetriever, HybridRetriever, LexicalRetriever, RankedRetriever, cache_key


class TestRetrieval(unittest.TestCase):
    def test_search_and_abstention(self):
        train = [{"ticket_id": i, "text": text, "language": "en", "queue": "ignored",
                  "type": "Request", "priority": "low"}
                 for i, text in enumerate(["Help with invoice", "Sign in", "Payment issue"])]
        for method in ["tfidf", "bm25"]:
            with self.subTest(method=method):
                retriever = LexicalRetriever(train, method)
                docs = retriever.invoke("Subject: invoice")
                self.assertEqual([d.metadata["ticket_id"] for d in docs], [0])
                self.assertEqual(retriever.invoke("unknownword"), [])
                with self.assertRaises(ValueError):
                    rank_examples([train[0]], retriever, 3)

    def test_rerank_unique_documents_by_text_before_cutoff(self):
        first = Mock()
        first.invoke.return_value = [
            Document(page_content=text, metadata={"ticket_id": i, "queue": "secret-label"})
            for i, text in [(1, "wrong"), (1, "wrong chunk"), (2, "correct"), (3, "unused")]]
        scorer = Mock()
        scorer.predict.return_value = [0.1, 0.9]
        retriever = RankedRetriever(first, 2, scorer)
        hits = rank_examples([{"ticket_id": 42, "text": "query"}], retriever, 1)
        scorer.predict.assert_called_once_with([("query", "wrong"), ("query", "correct")])
        self.assertEqual(hits[42][0]["ticket_id"], 2)

    def test_unjudged_pairs_are_not_treated_as_negative(self):
        rankings = {1: [{"ticket_id": 4}, {"ticket_id": 5}], 2: [{"ticket_id": 7}]}
        grades = {(1, 4): 1, (1, 5): 2, (1, 8): 2}
        scores = metrics(rankings, grades, 2)["summary"]
        self.assertEqual(scores["fully_judged"], 1)
        self.assertEqual(scores["precision"], 0.5)
        self.assertEqual(scores["rr"], 0.5)
        self.assertEqual(scores["pooled_recall"], 0.5)
        self.assertLess(scores["ndcg"], 1)
        self.assertIsNone(metrics(rankings, {}, 2)["summary"]["precision"])

    def test_hybrid_fuses_unique_ranks_and_preserves_input(self):
        def doc(i):
            return Document(page_content=str(i), metadata={"ticket_id": i, "retrieval_score": i / 10})

        lexical, dense = Mock(), Mock()
        lexical.invoke.return_value = [doc(3), doc(3), doc(2)]
        dense.invoke.return_value = [doc(1), doc(2)]
        hybrid = HybridRetriever(lexical, dense, count=3, rrf_k=10)
        docs = hybrid.invoke("query")
        self.assertEqual([d.metadata["ticket_id"] for d in docs], [2, 1, 3])
        self.assertEqual(docs[0].metadata["bm25_rank"], 2)
        self.assertEqual(docs[0].metadata["dense_rank"], 2)
        self.assertAlmostEqual(docs[0].metadata["retrieval_score"], 2 / 12)
        self.assertEqual(lexical.invoke.return_value[2].metadata["retrieval_score"], 0.2)
        with self.assertRaises(ValueError):
            RankedRetriever(hybrid, min_score=0.1)

    def test_threshold_uses_final_score_and_can_abstain(self):
        search, scorer = Mock(), Mock()
        search.invoke.return_value = [Document(page_content="ref", metadata={"ticket_id": 1,
                                                                          "retrieval_score": 0.99})]
        scorer.predict.return_value = [0.2]
        self.assertEqual(RankedRetriever(search, reranker=scorer, min_score=0.21).invoke("hi"), [])
        self.assertEqual(len(RankedRetriever(search, reranker=scorer, min_score=0.2).invoke("hi")), 1)
        self.assertEqual(RankedRetriever(search, min_score=1).invoke("hi"), [])
        scorer.predict.return_value = [float("nan")]
        with self.assertRaises(ValueError):
            RankedRetriever(search, reranker=scorer).invoke("hi")

    def test_filter_does_not_hide_unjudged_pairs(self):
        rankings = {1: [{"ticket_id": 3, "rerank_score": 0.7}, {"ticket_id": 4, "rerank_score": 0.3}],
                    2: [{"ticket_id": 5, "rerank_score": 0.2}],
                    3: [{"ticket_id": 6, "rerank_score": 0.1}]}
        grades = {(1, 3): 2, (1, 4): 1, (2, 5): 0, (3, 7): 2}
        scores = metrics(rankings, grades, 2, min_score=0.5)["summary"]
        self.assertEqual(scores["fully_judged"], 2)
        self.assertEqual(scores["abstained"], 1)
        self.assertEqual(scores["returned_precision"], 1)
        self.assertEqual(scores["precision"], 0.25)

    def test_dense_cosine_cache_and_zero_query(self):
        train = [{"ticket_id": i, "text": text, "language": "en", "queue": "ignored",
                  "type": "Request", "priority": "low"} for i, text in enumerate(["first", "next"])]
        encoder = Mock(spec=["encode"])
        encoder.encode.side_effect = [[[30, 40], [1, 0]], [[2, 0]], [[0, 0]]]
        with TemporaryDirectory() as directory:
            root = Path(directory)
            weights = root / "weights"
            weights.write_bytes(b"a")
            key = cache_key(train, root)
            self.assertNotEqual(key, cache_key(train[::-1], root))
            weights.write_bytes(b"b")
            self.assertNotEqual(key, cache_key(train, root))
            cache = root / "index.npy"
            retriever = DenseRetriever(train, encoder, cache=cache)
            docs = retriever.invoke("q")
            self.assertEqual([d.metadata["ticket_id"] for d in docs], [1, 0])
            self.assertAlmostEqual(docs[1].metadata["retrieval_score"], 0.6)
            self.assertEqual(DenseRetriever(train, encoder, cache=cache).invoke("unknown"), [])
            self.assertEqual(encoder.encode.call_count, 3)

    def test_onnx_pooling_and_logits(self):
        model = OnnxModel.__new__(OnnxModel)
        model.forward = Mock(return_value=np.array([[[1, 2], [3, 4]]]))
        self.assertEqual(model.encode(["example"]).tolist(), [[1, 2]])
        model.forward.return_value = np.array([[0.]])
        self.assertEqual(model.predict([("query", "passage")]).tolist(), [0.5])
        with self.assertRaises(ValueError):
            model.encode(["example"])

    @unittest.skipUnless(find_spec("torch"), "Optional tiny model requires PyTorch")
    def test_tiny_train_reload_and_split_check(self):
        from tiny_retrieval import TinyModel, fit
        train = [{"ticket_id": i, "text": f"Subject: item{i % 32}\nBody: item{i % 32} order"}
                 for i in range(160)]
        with TemporaryDirectory() as directory:
            fit(train, 42, Path(directory))
            model = TinyModel(directory, train)
            self.assertEqual(model.encode(["item0"]).shape, (1, 64))
            scores = model.predict([("item0", "item0"), ("unknown", "item0")])
            self.assertTrue(0 < scores[0] < 1)
            self.assertEqual(scores[1], 0)
            with self.assertRaises(ValueError):
                TinyModel(directory, train[:-1])

    def test_agent_omits_low_scoring_evidence_and_rank_metadata(self):
        from triage_langgraph import TicketTriageAgent
        search = Mock()
        search.invoke.return_value = [Document(page_content="old case", metadata={
            "ticket_id": 1, "queue": "Technical Support", "retrieval_score": 0.7, "dense_rank": 1})]
        query = {"ticket_id": 2, "text": "new case"}
        agent = TicketTriageAgent(Mock(), RankedRetriever(search, min_score=0.8))
        self.assertEqual(agent.retrieve_history(query), [])
        agent.retriever.min_score = 0.7
        self.assertEqual(agent.retrieve_history(query), [
            {"text": "old case", "ticket_id": 1, "queue": "Technical Support"}])
