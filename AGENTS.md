# sql-batcher

- **Domain terminology**: Read `GLOSSARY.md` before writing UI copy, API fields, or docs.
- **Frontend style & UX**: Read `docs/frontend-standards.md` before editing `frontend/`.
- **Verification**: Run `.venv/bin/python -m unittest discover -s tests -v` after code changes.
- **Run snapshot invariant**: `RunExecutor.resume_run` (`src/executor.py`) reuses `snapshot.sql` frozen in `data/results/<task_id>/<run_id>/manifest.json`; editing a task's SQL in `data/tasks.json` only takes effect on a new run.
- **Task deletion behavior**: `DataStore.delete_task` (`src/storage.py`) removes the entry from `data/tasks.json` only and leaves `data/results/<task_id>/` on disk.
- **Learning branch (`learn/fastapi`)**: `# TODO` and `TODO: [#待做task]` comments mark manual practice tasks; write high-level design comments only unless implementation is explicitly requested.
