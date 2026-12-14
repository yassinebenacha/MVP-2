"""Tests for the FastAPI ML service (backend/api.py), POST /predict.

The SentenceTransformer embedder is replaced by a tiny fake so the tests run
without downloading the ~470 MB multilingual model or installing PyTorch.
The classifiers are fakes too, except in the last test, which loads the real
.pkl files from backend/models/ to make sure they still deserialize and
predict on 384-dimensional MiniLM-sized vectors.
"""

import os
import sys

import numpy as np
import pytest
from fastapi.testclient import TestClient

BACKEND_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, BACKEND_DIR)

import api  # noqa: E402

EMBEDDING_DIM = 384  # paraphrase-multilingual-MiniLM-L12-v2 output size


class FakeEmbedder:
    def __init__(self):
        self.calls = []

    def encode(self, lines):
        self.calls.append(list(lines))
        return np.zeros((len(lines), EMBEDDING_DIM))


class FakeClassifier:
    """Labels a line as signal (1) when it ends with a full stop, else noise (0)."""

    def __init__(self, lines_ref, with_proba=False):
        self._lines_ref = lines_ref
        if with_proba:
            self.predict_proba = self._predict_proba

    def predict(self, embeddings):
        lines = self._lines_ref.calls[-1]
        return np.array([1 if line.endswith(".") else 0 for line in lines])

    def _predict_proba(self, embeddings):
        preds = self.predict(embeddings)
        return np.array([[0.2, 0.8] if p == 1 else [0.9, 0.1] for p in preds])


@pytest.fixture
def client(monkeypatch):
    embedder = FakeEmbedder()
    cache = {
        "embedder": embedder,
        "svm": FakeClassifier(embedder),
        "lr": FakeClassifier(embedder, with_proba=True),
    }
    monkeypatch.setattr(api, "_model_cache", cache)
    return TestClient(api.app)


def test_empty_text_returns_zero_metrics(client):
    res = client.post("/predict", json={"text": "  \n\n  ", "model": "svm"})
    assert res.status_code == 200
    assert res.json() == {
        "segments": [],
        "cleanedText": "",
        "metrics": {
            "totalSegments": 0,
            "noiseRemoved": 0,
            "contentRetained": 0,
            "cleaningRatio": 0.0,
        },
    }


def test_svm_splits_lines_and_keeps_signal(client):
    text = "Home | About\n\n  Machine learning is transforming NLP.  \nSubscribe now"
    res = client.post("/predict", json={"text": text, "model": "svm"})
    assert res.status_code == 200
    body = res.json()

    assert [s["text"] for s in body["segments"]] == [
        "Home | About",
        "Machine learning is transforming NLP.",
        "Subscribe now",
    ]
    assert [s["id"] for s in body["segments"]] == ["seg_1", "seg_2", "seg_3"]
    assert [s["isNoise"] for s in body["segments"]] == [True, False, True]
    assert [s["type"] for s in body["segments"]] == ["noise", "signal", "noise"]
    # The fake SVM has no predict_proba, so the API uses its fixed 0.95 score.
    assert all(s["score"] == 0.95 for s in body["segments"])
    assert body["cleanedText"] == "Machine learning is transforming NLP."
    assert body["metrics"] == {
        "totalSegments": 3,
        "noiseRemoved": 2,
        "contentRetained": 1,
        "cleaningRatio": 66.7,
    }


def test_lr_uses_predict_proba_for_scores(client):
    text = "First real sentence.\nMenu\nSecond real sentence."
    res = client.post("/predict", json={"text": text, "model": "lr"})
    assert res.status_code == 200
    body = res.json()
    assert [s["score"] for s in body["segments"]] == [0.8, 0.9, 0.8]
    assert body["cleanedText"] == "First real sentence.\n\nSecond real sentence."


def test_model_defaults_to_svm(client):
    res = client.post("/predict", json={"text": "One sentence."})
    assert res.status_code == 200
    assert res.json()["segments"][0]["score"] == 0.95


def test_unknown_model_falls_back_to_svm(client):
    res = client.post("/predict", json={"text": "One sentence.", "model": "bert"})
    assert res.status_code == 200
    assert res.json()["segments"][0]["score"] == 0.95


def test_missing_text_is_rejected(client):
    res = client.post("/predict", json={"model": "svm"})
    assert res.status_code == 422


def test_model_loading_failure_returns_503(monkeypatch):
    monkeypatch.setattr(api, "_model_cache", {})

    def broken_embedder():
        raise RuntimeError("no network")

    monkeypatch.setattr(api, "_get_embedder", broken_embedder)
    res = TestClient(api.app).post("/predict", json={"text": "x", "model": "svm"})
    assert res.status_code == 503
    assert "no network" in res.json()["detail"]


@pytest.mark.parametrize("name", ["svm", "lr"])
def test_committed_classifiers_load_and_predict(monkeypatch, name):
    monkeypatch.setattr(api, "_model_cache", {})
    clf = api._get_classifier(name)
    preds = clf.predict(np.zeros((2, EMBEDDING_DIM)))
    assert len(preds) == 2
    assert set(np.unique(preds)) <= {0, 1}
