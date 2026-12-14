# FFS Explorer

See [CLAUDE.md](CLAUDE.md) for repository guidance. For release reviews or changes
that can affect forensic results, see the [optional ground-truth checkpoint workflow](GROUND_TRUTH_CHECKPOINTS.md).

## Code graph (graphify)

A code graph of this repo can sit in `graphify-out/` (not committed; each
machine builds its own). If `graphify-out/graph.json` exists and the
`graphify` command is installed, use it for "where is X defined", "what calls
or imports Y" and "which tests cover Z" before searching the code by hand:

- `graphify def NAME`, `graphify callers NAME` (`--depth 3` for callers of
  callers), `graphify callees NAME`, `graphify importers FILE`,
  `graphify tests NAME`, `graphify outline FILE`: short `file:line` answers.
- `graphify query "<question>"` for how a feature spans several files.

Then read only the lines it points to. The graph shows structure, not the
rules: it does not replace ASSUMPTIONS.md, the conventions in CLAUDE.md, or
checking ground truth. About 8% of its links are inferred by a model, so
treat them as leads. After changing code, `graphify update .` refreshes it
(code only, no model, a few seconds). If the graph is missing or stale,
just work without it.
