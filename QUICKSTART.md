# PL/SQL → T-SQL Migrator — Quickstart

All tools used are FREE and OPEN-SOURCE.

## 1. Install dependencies

```bash
cd "plsql_migrator"
pip install -r requirements.txt
```

## 2. (Optional) Set up LLM for residual conversion

```bash
# Install Ollama from https://ollama.com (MIT license, free)
ollama serve                        # Start server
ollama pull codellama:13b           # ~7GB — best for SQL
# OR for smaller machines:
ollama pull deepseek-coder:6.7b    # ~4GB
```

## 3. Prepare your schema mapping CSV

Required columns: `source_table, source_column, target_table, target_column`

Optional: `source_schema, target_schema, target_type, notes`

Use `EXCLUDED` as target_table to mark tables to remove.

See `tests/fixtures/schema_mapping.csv` for an example.

## 4. Run via CLI

```bash
# Full migration (local repo, no SQL Server validation)
python3 cli.py migrate \
  --repo /path/to/oracle/sql/repo \
  --mapping schema_mapping.csv \
  --output ./output

# Full migration (GitHub repo + SQL Server validation)
python3 cli.py migrate \
  --repo https://github.com/your-org/oracle-repo \
  --mapping schema_mapping.csv \
  --output ./output \
  --sql-server "Server=localhost;Database=target_db;Trusted_Connection=yes" \
  --target-version 2019

# Assessment only (no conversion — shows complexity report)
python3 cli.py assess \
  --repo /path/to/oracle/repo \
  --mapping schema_mapping.csv
```

## 5. Run via Web UI (Streamlit)

```bash
streamlit run frontend/app.py
# Opens at http://localhost:8501
```

Pages:
- **Dashboard** — Run summary, status + confidence charts
- **New Migration** — Upload mapping CSV, configure and run
- **Results** — Browse objects, view Oracle→T-SQL side-by-side, download files
- **Manual Review Queue** — Objects needing DBA attention
- **Settings** — SQL Server connection, Ollama status, download CSV template

## 6. Run tests

```bash
python3 -m pytest tests/ -v
```

## Output files

```
output/
├── procedures/          # Per-procedure T-SQL files + .report.json
├── functions/
├── triggers/
├── packages/            # Flattened package procedures
├── schema/
│   └── V1__migration.sql   # Flyway-compatible ordered DDL
├── unmapped_identifiers.csv
├── manual_review_queue.csv
├── MIGRATION_REPORT.html
└── migration_state.db   # SQLite state tracker
```

## Confidence levels

| Level | Meaning |
|-------|---------|
| HIGH | 100% rule-converted, passes SQLFluff + SQL Server compile |
| MEDIUM | Rule + LLM, passes validation |
| LOW | Rule + LLM, SQLFluff only (no SQL Server) |
| MANUAL | Contains PRAGMA AUTONOMOUS_TRANSACTION, UTL_FILE, etc. |
| BLOCKED | ANTLR4 parse failure |
