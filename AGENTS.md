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

## Working alongside other agents

Several agents (Claude, Codex, Grok, Cursor, and Claude on the Windows PC)
work on this repo, sometimes at the same time. Each has its own folder, a
git worktree on its own branch:

| Agent | Folder | Branch |
|---|---|---|
| Claude (Mac) | `~/script/ios-ffs-browser` | `main` |
| Codex | `~/script/ffs-codex` | `codex/work` |
| Grok | `~/script/ffs-grok` | `grok/work` |
| Cursor | `~/script/ffs-cursor` | `cursor/work` |
| Claude (PC) | its own clone | `main`, pull before, push after |

- Work only in the folder you were started in. Never edit files in another
  agent's folder.
- Never `git stash`, `checkout --`, `restore`, `reset` or `clean` changes you
  did not make. If the tree holds changes that are not yours, leave them and
  say so.
- Before starting: `git fetch` and rebase your branch on `main`
  (`git rebase main`). Commit on your branch; the owner merges into `main`.
  Do not push to or merge into `main` unless the owner asks.
- Each folder builds its own code graph (`graphify update .`); `venv` is a
  link to the shared one in `~/script/ios-ffs-browser`.
