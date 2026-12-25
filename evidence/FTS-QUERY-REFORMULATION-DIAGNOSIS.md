# FTS query reformulation: bounded lexical diagnosis

## Scope

This note supports an agent-guidance change, not a ranking or accuracy claim.
Source inspected: `dfcf81b211073762bda7aad230f112a71c75f9fa`, tree
`b526c400342f2fb91580292e4d2e9225ba59bd6c`. The local probe used the pinned
LanceDB 0.38.0 runtime and a temporary four-row synthetic index. No original
document, evaluation answer, remote service, model or provider was accessed.

## Observed code behavior

- `engine/kb_common.py`, `fts_index_kwargs()`: the default configuration selects
  the simple tokenizer. LanceDB's pinned defaults enable English stemming and
  stop-word removal.
- `engine/kb_query.py`, `_sparse_leg()`: the supplied text goes directly to FTS.
  At the default cutoff of five, `search_with_translation()` considers 40
  candidates, orders the FTS leg by BM25 and ordinarily collapses by source path.
- `engine/andantino_bridge.py`, `_search_one()`: the FTS path disables query
  translation and semantic reranking. `alternate_query` is supplied by the
  client; `source` narrows the approved library.

These behaviors explain a risk: reformulating a conceptual question into generic
terms can remove the domain that distinguishes the intended relationship from
other uses of those terms. This alone does not establish an engine defect or
show where any missing supporting passage ranks.

## Synthetic probe

The four rows were:

| ID | Synthetic text |
| --- | --- |
| `api_identifier` | `bias_regularizer` |
| `single_term_regularization` | `regularization` |
| `single_term_bias` | `bias` |
| `causal_domain` | `causal treatment effect estimation` |

Index configuration: `FTS(base_tokenizer="simple", num_workers=1,
memory_limit=32)`. The last two options only bound this tiny index build.
The relevant commands were equivalent to:

```python
for query in ("regularization bias", "bias_regularizer"):
    tokens = [str(token) for token in table.tokenize(query, column="text")]
    rows = (table.search(query, query_type="fts")
            .select(["id", "_score"]).limit(10).to_list())
    print(query, tokens, [row["id"] for row in rows])
```

Recorded token and matching-ID output:

```text
regularization bias
  FtsToken(text="regular", position=0)
  FtsToken(text="bias", position=1)
  [api_identifier, single_term_regularization, single_term_bias]

bias_regularizer
  FtsToken(text="bias", position=0)
  FtsToken(text="regular", position=1)
  [api_identifier, single_term_regularization, single_term_bias]
```

The conceptual phrase and the API identifier reduce to the same two terms.
The string query also matches rows containing just one term. It does not require
every term, let alone the intended conceptual relationship. This is a local
demonstration of the configured defaults, not a measurement of a deployed
library's ranking or resource use.

## Smallest defensible change

Guide agents to retain the question's domain, entities and requested relationship
in an FTS reformulation; source-focus only on an actually returned relevant
source; inspect context when the passage connects the concepts; report
insufficient evidence when support remains missing.

Do not infer from this probe that stemming should be disabled, every query should
require all terms, candidate limits should increase, or a model should be added.
Those changes could trade away recall and need separate evidence.

## Evidence still needed

Compare the existing and guided workflows with the same result cutoff and call
budget. Record supporting passage coordinates, inspected text and abstentions;
keep previous unsupported outcomes unchanged. Check additional independent
paraphrase and distracting-term cases before claiming a general gain. A
successful retry on one previously failed question is a diagnostic result, not
an unbiased retrieval-quality estimate.
