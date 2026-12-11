import json
import math
import statistics
import time
from pathlib import Path


def load_cases(path):
    cases = json.loads(Path(path).read_text())
    if not isinstance(cases, list) or not cases:
        raise ValueError("Benchmark needs a non-empty array of query cases")
    for case in cases:
        query = case["query"]
        relevant = case["relevant"]
        if not isinstance(query, str) or not isinstance(relevant, list) or not relevant or not all(
            isinstance(resource, str) for resource in relevant
        ):
            raise ValueError("Each benchmark case needs a query and relevant resource IDs")
    return cases


def evaluate(store, actor, cases, mode, limit):
    details = []
    for case in cases:
        relevant = set(case["relevant"])
        start = time.perf_counter()
        response = store.search(actor, case["query"], limit, mode, record=False)
        latency = (time.perf_counter() - start) * 1000
        returned = [result["resource_id"] for result in response["results"]]
        ranks = [idx for idx, identifier in enumerate(returned, 1) if identifier in relevant]
        dcg = sum(1 / math.log2(idx + 1) for idx in ranks)
        ideal = sum(1 / math.log2(idx + 1) for idx in range(1, min(len(relevant), limit) + 1))
        details.append({
            **case, "returned": returned, "mrr": 1 / ranks[0] if ranks else 0,
            "recall": len(ranks) / len(relevant), "ndcg": dcg / ideal, "latency_ms": latency,
        })
    return {
        "mode": mode, "limit": limit, "queries": len(details),
        **{key: round(statistics.mean(row[key] for row in details), 4)
           for key in ("mrr", "recall", "ndcg", "latency_ms")},
        "details": details,
    }

