# Jupyter Notebooks for Zed

Zed extension that makes `.ipynb` files first-class citizens in Zed: syntax
highlighting, notebook-format diagnostics, one-keystroke pairing to a runnable
`# %%` cell script, full-notebook execution, and output management — wired into
Zed's **built-in Jupyter kernel REPL** for interactive, cell-by-cell execution
with rich output rendering.

## What you get

| Capability | How |
| --- | --- |
| Open / highlight `.ipynb` | Registered "Jupyter Notebook" language (tree-sitter JSON grammar, outline of keys, folding) |
| Validate notebooks | Live diagnostics: JSON errors with positions, nbformat structural warnings |
| Run cells interactively, rich outputs (plots, tables, errors) | Pair the notebook to a `# %%` percent script and use Zed's built-in REPL (`ctrl-shift-enter`), backed by real Jupyter kernels |
| Run **all** cells and save outputs into the `.ipynb` | `Jupyter: Run all cells` code action (uses `jupyter nbconvert --execute`) |
| Edit notebook content ergonomically | `Jupyter: Edit as paired Python script` ⇄ `Jupyter: Sync notebook from paired script` (outputs of unchanged cells are preserved, like Jupytext pairing) |
| Clear outputs | `Jupyter: Clear all outputs` code action |
| Create a notebook | Create an empty `foo.ipynb`, open it, accept the `Jupyter: Initialize empty notebook` action |

All notebook commands are exposed as **code actions**: open an `.ipynb` file and
run `editor: toggle code actions` (`cmd-.` on macOS).

## Requirements

- **Python 3** on your `PATH` (runs the bundled language server; stdlib only, no packages needed).
- For executing cells:
  - Interactive REPL: `pip install ipykernel` (see [Zed's REPL docs](https://zed.dev/docs/repl)).
  - Run-all-cells: `pip install nbconvert nbclient ipykernel`.

## Installation (dev extension)

1. Clone this repo.
2. In Zed: `zed: install dev extension` from the command palette, select this directory.
   (Zed compiles the Rust extension to WASM; you need `rustup` with the
   `wasm32-wasip2` target, which Zed will prompt to install.)

## Typical workflow

1. Open `analysis.ipynb` → highlighted JSON with live validation.
2. `cmd-.` → **Jupyter: Edit as paired Python script** → `analysis.py` opens,
   with your cells as `# %%` blocks (markdown cells become `# %% [markdown]` comments).
3. Edit and run cells in `analysis.py` with `ctrl-shift-enter` — Zed's built-in
   REPL runs them on a real Jupyter kernel and renders outputs (plots, tables,
   tracebacks) inline. Pick kernels with `repl: sessions`.
4. Back in `analysis.ipynb`: `cmd-.` → **Jupyter: Sync notebook from paired
   script**. Cell sources update in the buffer; outputs and execution counts of
   unchanged cells are preserved, changed cells are reset.
5. To refresh all stored outputs: save, then `cmd-.` → **Jupyter: Run all
   cells** — the notebook is executed top-to-bottom by a Jupyter kernel and
   outputs are written into the file.

## Enabling Zed's rendered notebook grid

Zed ships a complete native notebook editor (VSCode-style cell grid with
rendered markdown, per-cell run buttons, run-all, kernel picker, add/move
cells, rich outputs) compiled into the release binary but gated behind a staff
feature flag — or the `LOCAL_NOTEBOOK_DEV` environment variable.

To enable it (already done on this machine):

```sh
# Takes effect for GUI apps launched from now on:
launchctl setenv LOCAL_NOTEBOOK_DEV 1
# Persist across reboots via a LaunchAgent:
#   ~/Library/LaunchAgents/dev.zed.notebook-flag.plist
```

Restart Zed after setting it. `.ipynb` files then open in the rendered cell
grid instead of raw JSON.

**Caveat (upstream bug):** the grid only engages for notebooks opened inside a
folder workspace. Opening a notebook directly (`zed foo.ipynb`) creates a
single-file worktree whose relative path has no extension, so it falls back to
raw JSON — open the containing folder instead. A fix is on the
`notebook-grid-always-on` branch of the local Zed checkout (also removes the
feature-flag gate entirely for from-source builds).

## How this compares to VSCode's notebook editor

Zed's extension API (WASM plugins) can contribute languages, language servers,
themes, slash commands, and debuggers — it deliberately **cannot render custom
UI**, so no extension can draw a VSCode-style notebook cell grid. This
extension therefore delivers the notebook *workflow* through Zed's native
strengths:

- Interactive execution and rich output rendering come from Zed's **built-in
  REPL** (`crates/repl` in Zed), which speaks the real Jupyter kernel protocol.
- A native WYSIWYG notebook viewer exists in Zed core behind a feature flag
  (`crates/repl/src/notebook`); as it stabilizes, it complements this
  extension rather than conflicting with it.

## Repository layout

- `extension.toml` — extension manifest (language + language server + grammar).
- `src/jupyter.rs` — WASM extension entry point; materializes and launches the
  bundled language server with your worktree's Python.
- `server/zed_jupyter_ls.py` — the language server (pure stdlib LSP implementation).
- `server/test_server.py` — unit tests + a scripted end-to-end LSP session
  (`python3 server/test_server.py`).
- `languages/jupyter-notebook/` — language config and tree-sitter queries.
- `examples/demo.ipynb` — a sample notebook to try the workflow on.

## License

Apache-2.0
