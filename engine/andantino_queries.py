"""Bounded, client-supplied query variants; no translator or model runtime."""


def query_variants(query, alternate_query=None):
    """Keep the original, then at most one distinct translation or rephrasing."""
    values = [query] if alternate_query is None else [query, alternate_query]
    if any(not isinstance(value, str) or not 1 <= len(value.strip()) <= 500
           for value in values):
        raise ValueError("Each query must contain 1 to 500 nonblank characters")
    result, seen = [], set()
    for value in values:
        value = value.strip()
        key = " ".join(value.split()).casefold()
        if key not in seen:
            result.append(value)
            seen.add(key)
    return result


def combine_results(results, limit):
    """Fuse ranked passages, without adding or joining any source text.

    A score from one language is not comparable with another language's score.
    Reciprocal ranks give each searched variant the same weight. A repeated
    citation votes at most once per variant; ties favor original-query order.
    """
    if len(results) != 2:
        raise ValueError("Expected exactly two query results")
    ranked = {}
    for variant, result in enumerate(results):
        seen = set()
        for rank, hit in enumerate(result["hits"], 1):
            key = (hit["path"], hit.get("chunk_idx"), hit.get("start_line"))
            if key in seen:
                continue
            seen.add(key)
            if key not in ranked:
                ranked[key] = {**hit, "query_rrf": 0.0, "query_matches": []}
            row = ranked[key]
            row["query_rrf"] += 1.0 / (60 + rank)
            row["query_matches"].append(variant)
    hits = sorted(ranked.values(), key=lambda row: -row["query_rrf"])[:limit]
    for hit in hits:
        hit["query_rrf"] = round(hit["query_rrf"], 8)
    modes = [result["mode"] for result in results]
    fallbacks = [{"query_index": i, "reason": result["fallback_reason"]}
                 for i, result in enumerate(results) if result.get("fallback_reason")]
    return {
        "mode": modes[0] if len(set(modes)) == 1 else "mixed",
        "hits": hits, "confidence": None, "verdict": None,
        "query_strategy": "client_supplied_alternate", "query_count": 2,
        "query_modes": modes,
        **({"fallback_reason": "query_variant_fallback", "query_fallbacks": fallbacks}
           if fallbacks else {}),
    }
