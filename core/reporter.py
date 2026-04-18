"""
Output generator and HTML report builder.

Produces:
  - Per-object T-SQL files in output/
  - HTML migration report (Jinja2)
  - unmapped_identifiers.csv
  - manual_review_queue.csv
  - schema_migration.sql (Flyway-compatible ordered DDL)
"""
from __future__ import annotations

import csv
import json
import logging
from datetime import datetime
from pathlib import Path
from typing import Optional

logger = logging.getLogger(__name__)


class Reporter:
    def __init__(self, output_dir: str = "output"):
        self.output_dir = Path(output_dir)
        self._ensure_dirs()

    def _ensure_dirs(self):
        for sub in ["procedures", "functions", "triggers", "packages", "schema"]:
            (self.output_dir / sub).mkdir(parents=True, exist_ok=True)

    def write_object(
        self,
        object_type: str,
        schema: Optional[str],
        name: str,
        tsql: str,
        metadata: dict,
    ) -> str:
        """Write a single converted T-SQL object to disk. Returns output path."""
        sub = {
            "PROCEDURE": "procedures",
            "FUNCTION": "functions",
            "TRIGGER": "triggers",
            "PACKAGE_BODY": "packages",
            "PACKAGE_SPEC": "packages",
        }.get(object_type.upper(), "procedures")

        filename = f"{schema + '.' if schema else ''}{name}.sql"
        safe_filename = filename.replace("/", "_").replace("\\", "_")
        out_path = self.output_dir / sub / safe_filename

        header = (
            f"-- ============================================================\n"
            f"-- Object:     {object_type}: {schema + '.' if schema else ''}{name}\n"
            f"-- Confidence: {metadata.get('confidence', 'UNKNOWN')}\n"
            f"-- Generated:  {datetime.utcnow().isoformat()}\n"
            f"-- Unresolved: {metadata.get('unresolved_count', 0)} items\n"
            f"-- ============================================================\n\n"
        )
        out_path.write_text(header + tsql, encoding="utf-8")

        # Write companion JSON report
        report_path = out_path.with_suffix(".report.json")
        report_path.write_text(json.dumps(metadata, indent=2), encoding="utf-8")

        return str(out_path)

    def write_unmapped_csv(self, unmapped: list[dict]) -> str:
        path = self.output_dir / "unmapped_identifiers.csv"
        with open(path, "w", newline="", encoding="utf-8") as f:
            writer = csv.DictWriter(f, fieldnames=["identifier", "status", "action"])
            writer.writeheader()
            for row in unmapped:
                writer.writerow({
                    "identifier": row.get("identifier", ""),
                    "status": row.get("status", "UNMAPPED"),
                    "action": "Add to schema mapping CSV",
                })
        return str(path)

    def write_manual_review_csv(self, manual_items: list[dict]) -> str:
        path = self.output_dir / "manual_review_queue.csv"
        with open(path, "w", newline="", encoding="utf-8") as f:
            fieldnames = ["object_name", "object_type", "reason_code", "severity", "partial_tsql"]
            writer = csv.DictWriter(f, fieldnames=fieldnames)
            writer.writeheader()
            for item in manual_items:
                writer.writerow({
                    "object_name":  item.get("object_name", ""),
                    "object_type":  item.get("object_type", ""),
                    "reason_code":  item.get("reason_code", ""),
                    "severity":     item.get("severity", ""),
                    "partial_tsql": item.get("partial_tsql", "")[:200],
                })
        return str(path)

    def write_schema_migration(self, ordered_tsql_files: list[str]) -> str:
        """
        Concatenate all T-SQL files in dependency order into a single
        Flyway-compatible migration script.
        """
        path = self.output_dir / "schema" / "V1__migration.sql"
        parts = [
            "-- ============================================================\n"
            "-- Flyway Migration V1: PL/SQL → T-SQL Auto-Migration\n"
            f"-- Generated: {datetime.utcnow().isoformat()}\n"
            "-- ============================================================\n\n"
        ]
        for tsql_file in ordered_tsql_files:
            fp = Path(tsql_file)
            if fp.exists():
                parts.append(f"\n-- ── File: {fp.name} ────\n")
                parts.append(fp.read_text(encoding="utf-8"))
                parts.append("\nGO\n")

        path.write_text("".join(parts), encoding="utf-8")
        return str(path)

    def write_html_report(self, summary: dict, all_objects: list[dict], run_id: str) -> str:
        """Generate the HTML migration report."""
        path = self.output_dir / "MIGRATION_REPORT.html"
        html = _build_html_report(summary, all_objects, run_id)
        path.write_text(html, encoding="utf-8")
        return str(path)


def _build_html_report(summary: dict, objects: list[dict], run_id: str) -> str:
    by_status = summary.get("by_status", {})
    by_conf = summary.get("by_confidence", {})
    total = summary.get("total", 0)

    def _badge(status: str) -> str:
        colors = {
            "VALIDATED": "#22c55e", "CONVERTED": "#3b82f6",
            "MANUAL_REVIEW": "#f59e0b", "FAILED": "#ef4444",
            "PENDING": "#6b7280",
        }
        return f'<span style="background:{colors.get(status,"#94a3b8")};color:white;padding:2px 8px;border-radius:4px;font-size:12px">{status}</span>'

    def _conf_badge(conf: str) -> str:
        colors = {"HIGH": "#22c55e", "MEDIUM": "#3b82f6", "LOW": "#f59e0b", "MANUAL": "#ef4444", "BLOCKED": "#7c3aed"}
        return f'<span style="background:{colors.get(conf,"#94a3b8")};color:white;padding:2px 6px;border-radius:3px;font-size:11px">{conf}</span>'

    rows = "".join(
        f"""<tr>
            <td>{o.get("schema_name","")}</td>
            <td>{o.get("object_name","")}</td>
            <td>{o.get("object_type","")}</td>
            <td>{_badge(o.get("status",""))}</td>
            <td>{_conf_badge(o.get("confidence",""))}</td>
            <td>{o.get("unresolved_count",0)}</td>
            <td><small>{o.get("updated_at","")}</small></td>
        </tr>"""
        for o in objects
    )

    status_bars = "".join(
        f'<div style="margin:4px 0"><strong>{k}</strong>: {v} '
        f'<div style="background:#e5e7eb;height:10px;border-radius:5px;width:100%">'
        f'<div style="background:#3b82f6;height:10px;border-radius:5px;width:{int(v/max(total,1)*100)}%"></div>'
        f'</div></div>'
        for k, v in by_status.items()
    )

    return f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8">
<title>PL/SQL → T-SQL Migration Report</title>
<style>
  body {{ font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', sans-serif; margin: 0; padding: 20px; background: #f8fafc; color: #1e293b; }}
  h1 {{ color: #0f172a; }} h2 {{ color: #334155; border-bottom: 2px solid #e2e8f0; padding-bottom: 8px; }}
  .card {{ background: white; border-radius: 8px; padding: 20px; margin: 16px 0; box-shadow: 0 1px 3px rgba(0,0,0,0.1); }}
  .stat {{ display: inline-block; text-align: center; margin: 8px 16px; }}
  .stat .num {{ font-size: 32px; font-weight: bold; color: #3b82f6; }}
  table {{ width: 100%; border-collapse: collapse; font-size: 13px; }}
  th {{ background: #f1f5f9; padding: 8px 12px; text-align: left; border-bottom: 2px solid #e2e8f0; }}
  td {{ padding: 8px 12px; border-bottom: 1px solid #f1f5f9; }}
  tr:hover td {{ background: #f8fafc; }}
  .filter-bar {{ margin-bottom: 12px; }}
  input[type=text] {{ padding: 6px 12px; border: 1px solid #cbd5e1; border-radius: 4px; width: 300px; }}
</style>
</head>
<body>
<h1>PL/SQL → T-SQL Migration Report</h1>
<p>Run ID: <code>{run_id}</code> | Generated: {datetime.utcnow().strftime('%Y-%m-%d %H:%M UTC')}</p>

<div class="card">
  <h2>Summary</h2>
  <div>
    <div class="stat"><div class="num">{total}</div>Total Objects</div>
    <div class="stat"><div class="num" style="color:#22c55e">{by_status.get("VALIDATED",0)}</div>Validated</div>
    <div class="stat"><div class="num" style="color:#3b82f6">{by_status.get("CONVERTED",0)}</div>Converted</div>
    <div class="stat"><div class="num" style="color:#f59e0b">{by_status.get("MANUAL_REVIEW",0)}</div>Manual Review</div>
    <div class="stat"><div class="num" style="color:#ef4444">{by_status.get("FAILED",0)}</div>Failed</div>
  </div>
  <div style="margin-top:16px"><strong>By Status:</strong><br>{status_bars}</div>
  <div style="margin-top:12px"><strong>Confidence:</strong> {" | ".join(f"{k}: {v}" for k,v in by_conf.items())}</div>
</div>

<div class="card">
  <h2>All Objects</h2>
  <div class="filter-bar">
    <input type="text" id="filter" placeholder="Filter by name or type..." onkeyup="filterTable()">
  </div>
  <table id="objTable">
    <thead>
      <tr>
        <th>Schema</th><th>Name</th><th>Type</th>
        <th>Status</th><th>Confidence</th><th>Unresolved</th><th>Updated</th>
      </tr>
    </thead>
    <tbody>{rows}</tbody>
  </table>
</div>

<script>
function filterTable() {{
  var input = document.getElementById("filter").value.toLowerCase();
  var rows = document.getElementById("objTable").getElementsByTagName("tr");
  for (var i = 1; i < rows.length; i++) {{
    var text = rows[i].textContent.toLowerCase();
    rows[i].style.display = text.includes(input) ? "" : "none";
  }}
}}
</script>
</body>
</html>"""
