"""
Streamlit frontend for the PL/SQL → T-SQL Migration Tool.

Pages:
  1. Home / Dashboard   — Run summary, confidence distribution chart
  2. New Migration      — Configure and start a migration run
  3. Results            — Browse converted objects, search/filter
  4. Manual Review      — Objects requiring DBA attention
  5. Settings           — Connection strings, LLM config

Run with: streamlit run frontend/app.py
"""
from __future__ import annotations

import json
import subprocess
import sys
import os
import tempfile
from pathlib import Path

import streamlit as st

# ── Path setup ────────────────────────────────────────────────────────────────
# Add project root to sys.path so core modules are importable
ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(ROOT))

from core.state import MigrationState
from core.ingest import classify_files
from core.mapping import MappingRegistry

# ── Page config ───────────────────────────────────────────────────────────────
st.set_page_config(
    page_title="PL/SQL → T-SQL Migrator",
    page_icon="🔄",
    layout="wide",
    initial_sidebar_state="expanded",
)

# ── Sidebar navigation ────────────────────────────────────────────────────────
with st.sidebar:
    st.title("🔄 SQL Migrator")
    st.caption("PL/SQL → T-SQL (Free & Open-Source)")
    st.divider()
    page = st.radio(
        "Navigation",
        ["Dashboard", "New Migration", "Results", "Manual Review Queue", "Settings"],
        label_visibility="collapsed",
    )
    st.divider()
    # Quick status indicators
    _ollama_ok = _check_ollama()
    _ssms_ok = bool(st.session_state.get("sql_server_conn"))
    st.caption("Services")
    st.markdown(
        f"{'🟢' if _ollama_ok else '🔴'} Ollama LLM  \n"
        f"{'🟢' if _ssms_ok else '🟡'} SQL Server (optional)"
    )


# ── State helpers ─────────────────────────────────────────────────────────────
OUTPUT_DIR = ROOT / "output"
DB_PATH = OUTPUT_DIR / "migration_state.db"


def _get_state() -> MigrationState:
    return MigrationState(str(DB_PATH))


def _check_ollama() -> bool:
    try:
        import requests
        r = requests.get("http://localhost:11434/api/tags", timeout=2)
        return r.status_code == 200
    except Exception:
        return False


# ══════════════════════════════════════════════════════════════════════════════
# PAGE: Dashboard
# ══════════════════════════════════════════════════════════════════════════════
if page == "Dashboard":
    st.title("Migration Dashboard")

    try:
        state = _get_state()
        runs = state.list_runs()
    except Exception:
        runs = []

    if not runs:
        st.info("No migration runs yet. Go to **New Migration** to get started.")
    else:
        # Latest run summary
        latest = runs[0]
        run_id = latest["run_id"]
        summary = state.get_summary(run_id)
        total = summary.get("total", 0)
        by_status = summary.get("by_status", {})
        by_conf = summary.get("by_confidence", {})

        st.caption(f"Latest run: `{run_id}` · Started {latest.get('started_at','')[:16]}")

        col1, col2, col3, col4, col5 = st.columns(5)
        col1.metric("Total Objects", total)
        col2.metric("Validated", by_status.get("VALIDATED", 0), delta=None)
        col3.metric("Converted", by_status.get("CONVERTED", 0))
        col4.metric("Manual Review", by_status.get("MANUAL_REVIEW", 0))
        col5.metric("Failed", by_status.get("FAILED", 0))

        # Charts
        col_left, col_right = st.columns(2)

        with col_left:
            st.subheader("Status Distribution")
            if by_status:
                try:
                    import plotly.graph_objects as go
                    fig = go.Figure(go.Pie(
                        labels=list(by_status.keys()),
                        values=list(by_status.values()),
                        hole=0.4,
                        marker_colors=["#22c55e", "#3b82f6", "#f59e0b", "#ef4444", "#6b7280"],
                    ))
                    fig.update_layout(margin=dict(t=0, b=0, l=0, r=0), height=280)
                    st.plotly_chart(fig, use_container_width=True)
                except ImportError:
                    st.bar_chart(by_status)

        with col_right:
            st.subheader("Confidence Distribution")
            if by_conf:
                try:
                    import plotly.graph_objects as go
                    conf_order = ["HIGH", "MEDIUM", "LOW", "MANUAL", "BLOCKED"]
                    labels = [c for c in conf_order if c in by_conf]
                    values = [by_conf[c] for c in labels]
                    colors = {"HIGH": "#22c55e", "MEDIUM": "#3b82f6", "LOW": "#f59e0b",
                              "MANUAL": "#ef4444", "BLOCKED": "#7c3aed"}
                    fig2 = go.Figure(go.Bar(
                        x=labels, y=values,
                        marker_color=[colors.get(l, "#94a3b8") for l in labels],
                    ))
                    fig2.update_layout(margin=dict(t=0, b=0, l=0, r=0), height=280,
                                       yaxis_title="Objects")
                    st.plotly_chart(fig2, use_container_width=True)
                except ImportError:
                    st.bar_chart(by_conf)

        # Recent runs table
        st.subheader("All Runs")
        import pandas as pd
        df = pd.DataFrame(runs)[["run_id", "started_at", "repo_url", "status"]].head(10)
        st.dataframe(df, use_container_width=True, hide_index=True)

        # Report link
        report_path = OUTPUT_DIR / "MIGRATION_REPORT.html"
        if report_path.exists():
            with open(report_path, "r", encoding="utf-8") as f:
                html_content = f.read()
            st.download_button(
                "⬇ Download HTML Report",
                data=html_content,
                file_name="MIGRATION_REPORT.html",
                mime="text/html",
            )


# ══════════════════════════════════════════════════════════════════════════════
# PAGE: New Migration
# ══════════════════════════════════════════════════════════════════════════════
elif page == "New Migration":
    st.title("New Migration Run")

    with st.form("migration_form"):
        st.subheader("1. Source Repository")
        repo_url = st.text_input(
            "GitHub Repository URL (or local path)",
            placeholder="https://github.com/your-org/oracle-db or /path/to/local/repo",
        )

        st.subheader("2. Schema Mapping")
        mapping_file = st.file_uploader(
            "Upload Schema Mapping CSV or Excel",
            type=["csv", "xlsx", "xls"],
            help="Required columns: source_table, source_column, target_table, target_column",
        )

        col1, col2 = st.columns(2)
        with col1:
            st.subheader("3. SQL Server Target")
            sql_server = st.text_input(
                "Connection String (optional)",
                placeholder="Server=localhost;Database=target_db;Trusted_Connection=yes",
                value=st.session_state.get("sql_server_conn", ""),
                help="Leave blank to skip Layers 2 & 3 validation",
            )
            target_version = st.selectbox(
                "SQL Server Version",
                [2016, 2017, 2019, 2022],
                index=2,
            )

        with col2:
            st.subheader("4. LLM Settings")
            llm_model = st.selectbox(
                "Ollama Model",
                ["codellama:13b", "deepseek-coder:6.7b", "starcoder2:7b", "llama3:8b"],
                help="Model must be pulled with: ollama pull <model>",
            )
            use_llm = st.checkbox(
                "Enable LLM for residuals",
                value=_check_ollama(),
                disabled=not _check_ollama(),
                help="Requires Ollama running locally",
            )

        st.subheader("5. Options")
        col3, col4 = st.columns(2)
        with col3:
            object_types = st.multiselect(
                "Object types to migrate",
                ["PROCEDURE", "FUNCTION", "TRIGGER", "PACKAGE_BODY", "PACKAGE_SPEC"],
                default=["PROCEDURE", "FUNCTION", "TRIGGER", "PACKAGE_BODY"],
            )
            strict_mapping = st.checkbox("Strict mapping (error on conflicts)")
        with col4:
            output_dir = st.text_input("Output directory", value="output")

        submitted = st.form_submit_button("🚀 Start Migration", type="primary")

    if submitted:
        # Validate inputs
        errors = []
        if not repo_url:
            errors.append("Repository URL is required")
        if not mapping_file:
            errors.append("Schema mapping file is required")
        if errors:
            for e in errors:
                st.error(e)
        else:
            # Save mapping file to temp location
            with tempfile.NamedTemporaryFile(
                delete=False,
                suffix=Path(mapping_file.name).suffix,
            ) as tmp:
                tmp.write(mapping_file.read())
                mapping_tmp_path = tmp.name

            # Save SQL Server conn to session
            if sql_server:
                st.session_state["sql_server_conn"] = sql_server

            # Build CLI command
            types_arg = ",".join(object_types) if object_types else ""
            cmd = [
                sys.executable, str(ROOT / "cli.py"), "migrate",
                "--repo", repo_url,
                "--mapping", mapping_tmp_path,
                "--output", output_dir,
                "--target-version", str(target_version),
                "--llm-model", llm_model,
            ]
            if sql_server:
                cmd += ["--sql-server", sql_server]
            if types_arg:
                cmd += ["--types", types_arg]
            if strict_mapping:
                cmd.append("--strict-mapping")

            st.info(f"Running: `{' '.join(cmd)}`")

            # Stream output in the UI
            with st.status("Migration in progress...", expanded=True) as status_widget:
                output_container = st.empty()
                lines = []
                try:
                    process = subprocess.Popen(
                        cmd,
                        stdout=subprocess.PIPE,
                        stderr=subprocess.STDOUT,
                        text=True,
                        bufsize=1,
                    )
                    for line in process.stdout:
                        lines.append(line.rstrip())
                        output_container.code("\n".join(lines[-50:]))  # Show last 50 lines
                    process.wait()
                    if process.returncode == 0:
                        status_widget.update(label="Migration complete!", state="complete")
                        st.success("Migration finished. Check the **Dashboard** and **Results** tabs.")
                    else:
                        status_widget.update(label="Migration failed", state="error")
                        st.error("Migration failed. See output above for details.")
                except Exception as e:
                    st.error(f"Error starting migration: {e}")


# ══════════════════════════════════════════════════════════════════════════════
# PAGE: Results
# ══════════════════════════════════════════════════════════════════════════════
elif page == "Results":
    st.title("Conversion Results")

    try:
        state = _get_state()
        runs = state.list_runs()
    except Exception:
        st.info("No migration runs found.")
        runs = []

    if runs:
        import pandas as pd

        run_options = {f"{r['run_id']} ({r.get('started_at','')[:16]})": r["run_id"] for r in runs}
        selected_label = st.selectbox("Select Run", list(run_options.keys()))
        run_id = run_options[selected_label]

        objects = state.get_objects(run_id)

        # Filters
        col1, col2, col3 = st.columns(3)
        with col1:
            status_filter = st.selectbox(
                "Filter by Status",
                ["All", "VALIDATED", "CONVERTED", "MANUAL_REVIEW", "FAILED", "PENDING"],
            )
        with col2:
            conf_filter = st.selectbox(
                "Filter by Confidence",
                ["All", "HIGH", "MEDIUM", "LOW", "MANUAL", "BLOCKED"],
            )
        with col3:
            search = st.text_input("Search by name", placeholder="Search...")

        # Apply filters
        filtered = objects
        if status_filter != "All":
            filtered = [o for o in filtered if o["status"] == status_filter]
        if conf_filter != "All":
            filtered = [o for o in filtered if o["confidence"] == conf_filter]
        if search:
            filtered = [o for o in filtered if search.lower() in o["object_name"].lower()]

        st.caption(f"Showing {len(filtered)} of {len(objects)} objects")

        # Display table
        if filtered:
            df = pd.DataFrame(filtered)[[
                "schema_name", "object_name", "object_type",
                "status", "confidence", "unresolved_count", "updated_at"
            ]].rename(columns={
                "schema_name": "Schema", "object_name": "Name",
                "object_type": "Type", "status": "Status",
                "confidence": "Confidence", "unresolved_count": "Unresolved",
                "updated_at": "Updated",
            })

            # Color-code status column
            def _color_status(val):
                colors = {
                    "VALIDATED": "background-color: #dcfce7",
                    "CONVERTED": "background-color: #dbeafe",
                    "MANUAL_REVIEW": "background-color: #fef9c3",
                    "FAILED": "background-color: #fee2e2",
                }
                return colors.get(val, "")

            styled = df.style.applymap(_color_status, subset=["Status"])
            st.dataframe(styled, use_container_width=True, hide_index=True)

        # Object detail viewer
        st.subheader("View Converted T-SQL")
        obj_names = [f"{o['schema_name']}.{o['object_name']}" for o in filtered]
        if obj_names:
            selected_obj_label = st.selectbox("Select object to view", obj_names)
            selected_obj = next(
                (o for o in filtered
                 if f"{o['schema_name']}.{o['object_name']}" == selected_obj_label),
                None,
            )
            if selected_obj and selected_obj.get("output_path"):
                out_path = Path(selected_obj["output_path"])
                if out_path.exists():
                    tsql_content = out_path.read_text(encoding="utf-8")
                    col_a, col_b = st.columns(2)
                    with col_a:
                        st.caption("Converted T-SQL")
                        st.code(tsql_content, language="sql")
                    with col_b:
                        # Show original Oracle if available
                        source_path = selected_obj.get("source_path")
                        if source_path and Path(source_path).exists():
                            st.caption("Original Oracle PL/SQL")
                            oracle_content = Path(source_path).read_text(encoding="utf-8")
                            st.code(oracle_content, language="sql")
                    st.download_button(
                        "⬇ Download T-SQL",
                        data=tsql_content,
                        file_name=out_path.name,
                        mime="text/plain",
                    )
                else:
                    st.warning(f"Output file not found: {selected_obj['output_path']}")

        # Downloads section
        st.subheader("Downloads")
        dcol1, dcol2, dcol3 = st.columns(3)
        with dcol1:
            unmapped_path = OUTPUT_DIR / "unmapped_identifiers.csv"
            if unmapped_path.exists():
                st.download_button(
                    "⬇ Unmapped Identifiers CSV",
                    data=unmapped_path.read_bytes(),
                    file_name="unmapped_identifiers.csv",
                    mime="text/csv",
                )
        with dcol2:
            manual_path = OUTPUT_DIR / "manual_review_queue.csv"
            if manual_path.exists():
                st.download_button(
                    "⬇ Manual Review Queue CSV",
                    data=manual_path.read_bytes(),
                    file_name="manual_review_queue.csv",
                    mime="text/csv",
                )
        with dcol3:
            schema_path = OUTPUT_DIR / "schema" / "V1__migration.sql"
            if schema_path.exists():
                st.download_button(
                    "⬇ Migration Script (Flyway)",
                    data=schema_path.read_bytes(),
                    file_name="V1__migration.sql",
                    mime="text/plain",
                )


# ══════════════════════════════════════════════════════════════════════════════
# PAGE: Manual Review Queue
# ══════════════════════════════════════════════════════════════════════════════
elif page == "Manual Review Queue":
    st.title("Manual Review Queue")
    st.info(
        "These objects require DBA attention — they contain Oracle constructs "
        "with no direct T-SQL equivalent (e.g. PRAGMA AUTONOMOUS_TRANSACTION, "
        "UTL_FILE, database links). Each has a comment block with options."
    )

    try:
        state = _get_state()
        runs = state.list_runs()
    except Exception:
        runs = []
        st.warning("No migration runs found.")

    if runs:
        import pandas as pd

        run_id = runs[0]["run_id"]
        manual_items = state.get_manual_review_queue(run_id)

        if not manual_items:
            st.success("No items in the manual review queue for the latest run!")
        else:
            st.warning(f"{len(manual_items)} objects need manual DBA review")

            for item in manual_items:
                with st.expander(
                    f"{item['object_type']}: {item.get('schema_name','')}.{item['object_name']}  "
                    f"{'⛔' if item['confidence'] in ('MANUAL','BLOCKED') else '⚠️'}"
                ):
                    col_a, col_b = st.columns([1, 2])
                    with col_a:
                        st.markdown(f"**Status:** `{item['status']}`")
                        st.markdown(f"**Confidence:** `{item['confidence']}`")
                        st.markdown(f"**Unresolved:** {item.get('unresolved_count', 0)} items")
                        st.markdown(f"**Source:** `{item.get('source_path','N/A')}`")

                    with col_b:
                        out_path = item.get("output_path")
                        if out_path and Path(out_path).exists():
                            tsql = Path(out_path).read_text(encoding="utf-8")
                            st.code(tsql[:2000] + ("..." if len(tsql) > 2000 else ""), language="sql")
                        else:
                            st.caption("Output file not available")

                    # Mark as resolved button
                    if st.button(
                        f"✅ Mark as Resolved", key=f"resolve_{item['object_name']}"
                    ):
                        state.upsert_object(
                            run_id, item.get("schema_name"), item["object_name"],
                            item["object_type"], "VALIDATED", "MEDIUM",
                        )
                        st.success(f"{item['object_name']} marked as resolved")
                        st.rerun()


# ══════════════════════════════════════════════════════════════════════════════
# PAGE: Settings
# ══════════════════════════════════════════════════════════════════════════════
elif page == "Settings":
    st.title("Settings")

    st.subheader("SQL Server Connection")
    conn = st.text_input(
        "Connection String",
        value=st.session_state.get("sql_server_conn", ""),
        placeholder="Server=localhost;Database=target_db;Trusted_Connection=yes",
        type="password",
    )
    if st.button("Save Connection"):
        st.session_state["sql_server_conn"] = conn
        st.success("Saved")

    st.divider()
    st.subheader("Ollama LLM Status")
    ollama_ok = _check_ollama()
    if ollama_ok:
        st.success("✅ Ollama is running at http://localhost:11434")
        try:
            import requests
            models = requests.get("http://localhost:11434/api/tags", timeout=2).json()
            model_names = [m["name"] for m in models.get("models", [])]
            st.write("Available models:", ", ".join(model_names) if model_names else "None pulled yet")
            st.code("ollama pull codellama:13b   # Recommended for SQL tasks (~7GB)")
        except Exception:
            pass
    else:
        st.error("❌ Ollama not running")
        st.code("""# Install Ollama (free, MIT license):
# https://ollama.com

# Start server:
ollama serve

# Pull a model:
ollama pull codellama:13b   # Best for SQL (~7GB RAM needed)
# OR for smaller machines:
ollama pull deepseek-coder:6.7b  # (~4GB RAM)""", language="bash")

    st.divider()
    st.subheader("SQLFluff Status")
    try:
        result = subprocess.run(["sqlfluff", "--version"], capture_output=True, text=True, timeout=5)
        st.success(f"✅ SQLFluff: {result.stdout.strip()}")
    except Exception:
        st.error("❌ SQLFluff not found")
        st.code("pip install sqlfluff", language="bash")

    st.divider()
    st.subheader("CSV Mapping Template")
    template = "source_schema,source_table,source_column,target_schema,target_table,target_column,target_type,notes\n"
    template += "HR,EMPLOYEES,EMPLOYEE_ID,dbo,employees,employee_id,INT,\n"
    template += "HR,EMPLOYEES,HIRE_DATE,dbo,employees,hire_date,DATE,\n"
    template += "HR,DEPARTMENTS,,dbo,departments,,,Table rename only\n"
    template += "FINANCE,OLD_LEDGER,,,,,,EXCLUDED\n"
    st.download_button(
        "⬇ Download Mapping Template",
        data=template,
        file_name="schema_mapping_template.csv",
        mime="text/csv",
    )
