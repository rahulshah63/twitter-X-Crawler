---
name: datasette
description: Explore or publish SQLite data with Datasette. Use when the user wants a browsable data website, JSON API, local database inspection, metadata configuration, or Datasette deployment.
---

# Datasette

Use the workspace executable at `.venv/bin/datasette`. Confirm it is available
before a task; Datasette requires Python 3.8 or newer.

For local exploration, run:

```bash
.venv/bin/datasette serve path/to/database.db
```

Datasette serves the interactive site and JSON API on port 8001 by default.
Open it through `http://localhost:8001/` in this workspace.

Use `-m metadata.json` when the user provides title, license, or source metadata.
Publishing with `datasette publish` needs the selected provider configured and
explicit authorization because it creates external resources.

Upstream instructions: https://github.com/simonw/datasette
