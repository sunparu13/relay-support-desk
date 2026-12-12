from collections import Counter

from sklearn.feature_extraction.text import TfidfVectorizer
from sklearn.linear_model import LogisticRegression

from ticket_data import LABELS


class Baseline:
    """Fit the same features on the training set for all three targets."""

    def __init__(self, train, method="tfidf", seed=42):
        self.method = method
        self.models = {}
        if method == "majority":
            self.common = {}
            for key in LABELS:
                counts = Counter(ticket[key] for ticket in train)
                self.common[key] = counts.most_common(1)[0][0]
            return

        self.vectorizer = TfidfVectorizer(ngram_range=(1, 2), min_df=3, sublinear_tf=True)
        features = self.vectorizer.fit_transform(t["text"] for t in train)
        weights = "balanced" if method == "balanced" else None
        for key in LABELS:
            model = LogisticRegression(class_weight=weights, max_iter=300, random_state=seed, solver="lbfgs")
            model.fit(features, [ticket[key] for ticket in train])
            self.models[key] = model

    def triage(self, ticket):
        if self.method == "majority":
            return self.common.copy()
        features = self.vectorizer.transform([ticket["text"]])
        result = {}
        for key, model in self.models.items():
            result[key] = str(model.predict(features)[0])
        return result
