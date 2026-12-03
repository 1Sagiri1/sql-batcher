# Frontend Standards

Judgement-call guidelines for editing `frontend/`. Mechanical checks (DOM ID matching, `STATIC_FILES` asset registration, `app.js` syntax, and banned glossary terms) live in `tests/test_frontend_contract.py`.

## Visual Language

- **Concentric rounded hierarchy**: Outer panels and masthead use `20px` radius (`--r-xl`), inner trays use `15px` (`--r-lg`), nested items use `12px` (`--r-md`), and tabs, status badges, segmented switches, and inline pills use `999px` (`--r-pill`).
- **Soft surface layering**: Separate regions with generous padding, subtle `--surface` tint, and diffused shadows rather than flush edge-to-edge 90-degree dividers.
- **Dual theme parity**: Maintain Ayu Light (`[data-theme="light"]`) and Catppuccin Frappé (`[data-theme="dark"]`) CSS custom properties with warm/soft accents and clear text contrast in both modes.
- **Typography**: Keep body text on a 3-step scale (`--text-heading`, `--text-body`, `--text-sm` >= `13px`) and apply `font-variant-numeric: tabular-nums` to polling counters, progress, timers, and byte readouts.

## Layout & Workflow Invariants

- **Always-visible drop zone**: Keep `#dropZone` visible after files are imported (compact state) so users can continue dragging additional files; hide only the empty preview workbench when zero files are imported.
- **Sticky task list**: Keep `.task-list-pane` sticky with independent scrolling on desktop so switching tasks stays reachable when history runs grow long.
- **Task detail grouping**: Present core bindings first (aligned row + dedicated full-width column status bar), SQL template immediately below, and execution/export parameters inside the collapsible `<details>` disclosure with a live summary.

## Buttons & Interaction

- **4-tier button hierarchy**: Reserve solid `.btn-primary` for the single highest-priority CTA in context (`新建运行`); use `.btn-soft-brand` for secondary frequent actions (`并行运行全部任务`, tile `运行`/`继续`, `重载并测试全部`), default outlined buttons for routine actions, and `.btn-quiet` for auxiliary toggles.
- **2-tier sizing & icons**: Use default `md` (`36px`) in headers/toolbars and compact `.btn-sm` (`30px`) inside task tiles and history run rows. Pair key actions with matching outline SVGs (`stroke-width="2"`, `aria-hidden="true"`).
- **Safe destructive & async feedback**: Keep destructive triggers visually quiet until hover/focus (`.btn-danger-ghost`), separate them from primary actions, and confirm via the dual-theme `<dialog id="confirmDialog">` (and `showToast`) instead of native `window.confirm` / `alert`. Guard async actions against double clicks with `disabled` and `aria-busy="true"`.

## Local Verification

- Run `.venv/bin/python -m unittest discover -s tests -v` after edits.
- Prefer incremental `edit_file` changes on existing frontend files over full-file rewrites.
- Leave visual inspection to the user's running local server (`http://127.0.0.1:8765/`) unless browser automation is explicitly requested.
