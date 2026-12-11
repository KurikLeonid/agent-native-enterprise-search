import http.client
import json
import math
import re
from collections import Counter
from functools import lru_cache

WEIGHTS = {"title": 4.0, "description": 2.0, "capabilities": 3.0, "limitations": 0.1,
           "keywords": 2.0, "type": 0.5, "domain": 0.5, "path": 0.5, "language": 0.2}


def tokens(text):
    return re.findall(r"[^\W_]+", text.casefold())


def field_text(resource, field):
    value = resource.get(field, "")
    return " ".join(value) if isinstance(value, list) else value


@lru_cache(maxsize=16384)
def token_counts(text):
    return Counter(tokens(text))


def bm25(query, resources, weights):
    terms = set(tokens(query))
    scores = [0.0] * len(resources)
    for field, weight in weights.items():
        documents = [token_counts(field_text(resource, field)) for resource in resources]
        lengths = [document.total() for document in documents]
        average_length = sum(lengths) / len(documents) if documents else 0
        if not average_length or not weight:
            continue
        for term in sorted(terms):
            frequency = sum(term in document for document in documents)
            idf = math.log1p((len(documents) - frequency + 0.5) / (frequency + 0.5))
            for idx, document in enumerate(documents):
                count = document[term]
                if count:
                    norm = 1.2 * (0.25 + 0.75 * lengths[idx] / average_length)
                    scores[idx] += weight * idf * count * 2.2 / (count + norm)
    return sorted(((idx, score) for idx, score in enumerate(scores) if score > 0),
                  key=lambda item: (-item[1], resources[item[0]]["resource_id"]))


class OllamaEmbedder:
    def __init__(self, model, port=11434):
        self.model = model
        self.port = port

    @lru_cache(maxsize=2048)
    def __call__(self, text):
        body = json.dumps({"model": self.model, "input": text, "truncate": True})
        connection = http.client.HTTPConnection("127.0.0.1", self.port, timeout=8)
        try:
            connection.request("POST", "/api/embed", body=body,
                               headers={"Content-Type": "application/json"})
            with connection.getresponse() as response:
                if response.status != 200:
                    raise RuntimeError(f"Local embedding provider returned HTTP {response.status}")
                vector = json.loads(response.read(1024 * 1024))["embeddings"][0]
                length = math.hypot(*vector)
                if length > 0 and math.isfinite(length):
                    return tuple(value / length for value in vector)
        except (OSError, http.client.HTTPException, KeyError, ValueError, IndexError, TypeError) as error:
            raise RuntimeError("Local embedding provider could not produce a vector") from error
        finally:
            connection.close()
        raise RuntimeError("Local embedding provider returned an invalid vector")


def semantic(query, resources, embedder):
    if not resources:
        return []
    query_vector = embedder(query)
    matches = []
    for idx, resource in enumerate(resources):
        representation = "\n".join(field_text(resource, field) for field in WEIGHTS)
        vector = embedder(representation)
        if len(query_vector) != len(vector):
            raise RuntimeError("Embedding provider returned inconsistent vector dimensions")
        score = sum(left * right for left, right in zip(query_vector, vector))
        matches.append((idx, score))
    return sorted(matches, key=lambda item: (-item[1], resources[item[0]]["resource_id"]))


def rank(query, resources, mode, embedder=None, weights=None, rrf_constant=60):
    query_terms = " " + " ".join(tokens(query)) + " "
    resources = [
        resource for resource in resources
        if not any(phrase and f" {phrase} " in query_terms
                   for phrase in (" ".join(tokens(negative)) for negative in resource.get("negative_keywords", ())))
    ]
    lexical = bm25(query, resources, WEIGHTS if weights is None else weights) if mode != "semantic" else []
    if mode == "bm25":
        return [(resources[idx], score) for idx, score in lexical]
    vectors = semantic(query, resources, embedder)
    if mode == "semantic":
        return [(resources[idx], score) for idx, score in vectors]
    fused = Counter()
    for results in (lexical, vectors):
        for position, (idx, _) in enumerate(results, 1):
            fused[idx] += 1 / (rrf_constant + position)
    ordered = sorted(fused.items(), key=lambda item: (-item[1], resources[item[0]]["resource_id"]))
    return [(resources[idx], score) for idx, score in ordered]
