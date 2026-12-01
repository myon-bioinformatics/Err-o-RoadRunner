# Err-o-RoadRunner error guide: cross-repository proposal

An additive, stdlib-only prototype for building an **offline, provenance-bearing**
error advice graph. Domain knowledge remains in Err-o-RoadRunner; the vector
index API stays in ONTO ([PR #51](https://github.com/myon-bioinformatics/ONTO/pull/51)).

```bash
# Using a checkout containing ONTO PR #51, not yet merged to ONTO/main:
PYTHONPATH=../ONTO python -S scripts/error_guide.py build
PYTHONPATH=../ONTO python -S scripts/error_guide.py query ImportError
PYTHONPATH=../ONTO python -S scripts/error_guide.py query 'No module named yaml'
python -S -m unittest discover -s tests -p 'test_error_guide.py'
```

- Build reads `docs/error-guide-rules.json` (curated candidate explanations)
  and `docs/usage/triage-events.jsonl` (cross-repo, observed exception types).
- Output `docs/usage/error-guide.json` includes sorted **nodes/edges**, `kg-vectors/1`
  lexical TF-IDF index from ONTO, distinct CI run coverage, a maximum of three
  illustrative links per exception, plus SHA-256 of both input files.
- Rebuilding unchanged data is a no-op; no model runs or network calls.
- Similar past exceptions **do not establish that their root cause or suggested fix
  is the same**. Causes and actions are marked `hypothesis`.
- The builder does not generate neural embeddings. If those are supplied offline
  later, keep a separate model/dimension/revision-specific dense vector artifact;
  never label n-gram TF-IDF as a semantic embedding.
- Add only after ONTO vector API is pinned and its CI passes; this proposal does
  not change Err-o-RoadRunner's existing fast success path or CLI.

This prototype's tests use an injected minimal vector adapter. They verify the
advice graph contract, provenance, repeated/invalid events, and no-op builds;
full ONTO ranking, large-corpus and real CLI integration still require testing.
