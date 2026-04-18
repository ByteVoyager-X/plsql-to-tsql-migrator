"""
CLI entry point for the PL/SQL → T-SQL Migration Tool.

Commands:
  migrate   — Full pipeline: ingest → map → transform → validate → report
  assess    — Assessment only (no conversion) — shows complexity + unmapped IDs
  validate  — Validate existing output against SQL Server
  resume    — Resume a previous run (re-process FAILED/PENDING objects only)
  report    — Regenerate report from existing state DB
"""
from __future__ import annotations

import logging
import sys
from pathlib import Path

import click
from rich.console import Console
from rich.table import Table
from rich.progress import Progress, SpinnerColumn, BarColumn, TextColumn, TimeElapsedColumn
from rich import print as rprint

from core.ingest import classify_files, clone_repository
from core.mapping import MappingRegistry
from core.dependency import build_dependency_graph
from core.transformer import PlSqlTransformer
from core.llm.ollama_client import OllamaClient
from core.llm.vector_store import FewShotStore
from core.llm.self_correction import LLMResidualConverter
from core.validator import Validator
from core.state import MigrationState
from core.reporter import Reporter

console = Console()
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)


@click.group()
def main():
    """PL/SQL → T-SQL Migration Tool (Free & Open-Source)"""
    pass


@main.command()
@click.option("--repo", required=True, help="GitHub repo URL or local path to PL/SQL files")
@click.option("--mapping", required=True, multiple=True, help="Path to CSV/Excel schema mapping file (can specify multiple)")
@click.option("--output", default="output", show_default=True, help="Output directory for T-SQL files and report")
@click.option("--sql-server", default=None, help="SQL Server connection string for Layer 2/3 validation")
@click.option("--llm-model", default="codellama:13b", show_default=True, help="Ollama model name (requires Ollama installed)")
@click.option("--target-version", default=2019, type=int, show_default=True, help="SQL Server target version (2016/2019/2022)")
@click.option("--types", default=None, help="Comma-separated object types to include (e.g. PROCEDURE,FUNCTION)")
@click.option("--strict-mapping", is_flag=True, help="Raise error on mapping conflicts instead of warning")
@click.option("--local-dir", default=".tmp/repo", show_default=True, help="Local directory for cloned repo")
def migrate(
    repo, mapping, output, sql_server, llm_model,
    target_version, types, strict_mapping, local_dir,
):
    """Run the full PL/SQL → T-SQL migration pipeline."""

    console.rule("[bold blue]PL/SQL → T-SQL Migration")

    # ── Initialise components ─────────────────────────────────────────────────
    state = MigrationState(str(Path(output) / "migration_state.db"))
    reporter = Reporter(output)
    run_id = state.create_run(repo_url=repo, mapping_file=",".join(mapping))
    rprint(f"[dim]Run ID: {run_id}[/dim]")

    # ── Ingest ────────────────────────────────────────────────────────────────
    with console.status("[cyan]Cloning/scanning repository..."):
        if repo.startswith("http") or repo.startswith("git@"):
            repo_path = clone_repository(repo, local_dir)
        else:
            repo_path = repo

        include = set(types.upper().split(",")) if types else None
        objects = classify_files(repo_path, include_types=include)

    if not objects:
        rprint("[red]No PL/SQL objects found. Check --repo path and file extensions.[/red]")
        sys.exit(1)

    rprint(f"[green]Found {len(objects)} objects[/green]")

    # ── Schema mapping ────────────────────────────────────────────────────────
    with console.status("[cyan]Loading schema mapping..."):
        mapping_registry = MappingRegistry(list(mapping), strict_conflicts=strict_mapping)
    rprint(f"[green]Mapping loaded: {mapping_registry.stats.mapped} mapped, "
           f"{mapping_registry.stats.excluded} excluded, "
           f"{len(mapping_registry.stats.conflicts)} conflicts[/green]")

    # ── Dependency graph ──────────────────────────────────────────────────────
    with console.status("[cyan]Building dependency graph..."):
        graph = build_dependency_graph(objects)
        batches = graph.topological_batches()

    if graph.cycles:
        rprint(f"[yellow]⚠ {len(graph.cycles[0])} objects in circular dependencies — will be converted but need review[/yellow]")

    # ── LLM setup (optional) ─────────────────────────────────────────────────
    ollama = OllamaClient(model=llm_model)
    store = FewShotStore()
    llm_converter = LLMResidualConverter(
        ollama=ollama, store=store, target_version=target_version
    )
    if ollama.is_available():
        rprint(f"[green]✓ Ollama available (model: {llm_model})[/green]")
    else:
        rprint("[yellow]⚠ Ollama not available — rule-engine only mode (more MANUAL_REVIEW items)[/yellow]")

    # ── Transformer & Validator ────────────────────────────────────────────────
    transformer = PlSqlTransformer(mapping_registry, target_version=target_version)
    validator = Validator(sqlserver_conn_str=sql_server)
    if sql_server:
        rprint("[green]✓ SQL Server connection configured[/green]")
    else:
        rprint("[yellow]⚠ No SQL Server connection — validation Layer 1 only[/yellow]")

    # ── Process objects ───────────────────────────────────────────────────────
    obj_lookup = {f"{o.schema or ''}.{o.name}": o for o in objects}
    ordered_output_files = []

    total_objects = len(objects)
    processed = converted = failed = manual = 0

    with Progress(
        SpinnerColumn(),
        TextColumn("[progress.description]{task.description}"),
        BarColumn(),
        TextColumn("{task.completed}/{task.total}"),
        TimeElapsedColumn(),
        console=console,
    ) as progress:
        task = progress.add_task("Converting...", total=total_objects)

        for batch in batches:
            for obj_key in batch:
                obj = obj_lookup.get(obj_key)
                if not obj:
                    progress.advance(task)
                    continue

                state.upsert_object(
                    run_id, obj.schema, obj.name, obj.object_type, "PENDING",
                    source_path=obj.path
                )

                progress.update(task, description=f"[cyan]{obj.object_type}: {obj.name}")

                try:
                    # Transform
                    result = transformer.transform(
                        oracle_sql=obj.raw_content,
                        object_name=obj.name,
                        object_type=obj.object_type,
                        schema=obj.schema,
                    )

                    # LLM for residuals
                    tsql = result.converted_tsql
                    if result.unresolved_nodes and ollama.is_available():
                        for node in result.unresolved_nodes:
                            if node.severity.value in ("CRITICAL", "HIGH"):
                                replacement, success = llm_converter.convert_residual(
                                    node, obj.name
                                )
                                if success:
                                    tsql = tsql.replace(
                                        f"/* [UNRESOLVED:{node.reason_code}]",
                                        replacement, 1,
                                    )

                    # Validate
                    val_result = validator.validate(tsql, obj.name, result.confidence)

                    # Write output
                    out_path = reporter.write_object(
                        object_type=obj.object_type,
                        schema=obj.schema,
                        name=obj.name,
                        tsql=tsql,
                        metadata={
                            "confidence": val_result.final_confidence,
                            "unresolved_count": len(result.unresolved_nodes),
                            "rule_log": result.rule_log,
                            "validation_errors": val_result.errors,
                            "validation_warnings": val_result.warnings,
                        },
                    )
                    ordered_output_files.append(out_path)

                    # Determine final status
                    final_status = (
                        "VALIDATED" if val_result.passed_layer2
                        else "CONVERTED" if val_result.passed_layer1
                        else "FAILED"
                    )
                    if val_result.final_confidence == "MANUAL":
                        final_status = "MANUAL_REVIEW"
                        manual += 1
                    elif final_status == "FAILED":
                        failed += 1
                    else:
                        converted += 1

                    state.upsert_object(
                        run_id, obj.schema, obj.name, obj.object_type,
                        final_status, val_result.final_confidence,
                        source_path=obj.path, output_path=out_path,
                        unresolved_count=len(result.unresolved_nodes),
                        rule_log=result.rule_log,
                    )

                except Exception as e:
                    logger.exception("Error converting %s: %s", obj.name, e)
                    state.upsert_object(
                        run_id, obj.schema, obj.name, obj.object_type,
                        "FAILED", "BLOCKED",
                        source_path=obj.path,
                        error_text=str(e)[:500],
                    )
                    failed += 1

                processed += 1
                progress.advance(task)

    # ── Finalize outputs ──────────────────────────────────────────────────────
    with console.status("[cyan]Generating report..."):
        unmapped = mapping_registry.get_unmapped_report()
        manual_queue = state.get_manual_review_queue(run_id)
        summary = state.get_summary(run_id)
        all_objs = state.get_objects(run_id)

        reporter.write_unmapped_csv(unmapped)
        reporter.write_manual_review_csv([
            {"object_name": m["object_name"], "object_type": m["object_type"],
             "reason_code": "", "severity": m["confidence"], "partial_tsql": ""}
            for m in manual_queue
        ])
        reporter.write_schema_migration(ordered_output_files)
        report_path = reporter.write_html_report(summary, all_objs, run_id)
        state.complete_run(run_id)

    # ── Final summary table ───────────────────────────────────────────────────
    console.rule("[bold green]Migration Complete")
    table = Table(title=f"Run {run_id} Summary")
    table.add_column("Metric", style="bold")
    table.add_column("Value", style="cyan")
    table.add_row("Total objects", str(total_objects))
    table.add_row("Converted/Validated", f"[green]{converted}[/green]")
    table.add_row("Manual review required", f"[yellow]{manual}[/yellow]")
    table.add_row("Failed", f"[red]{failed}[/red]")
    table.add_row("Unmapped identifiers", str(len(unmapped)))
    table.add_row("Report", f"[link={report_path}]{report_path}[/link]")
    console.print(table)


@main.command()
@click.option("--repo", required=True)
@click.option("--mapping", required=True, multiple=True)
def assess(repo, mapping):
    """Assessment only — classify objects and report complexity without converting."""
    if repo.startswith("http") or repo.startswith("git@"):
        repo_path = clone_repository(repo, ".tmp/repo_assess")
    else:
        repo_path = repo

    objects = classify_files(repo_path)
    mapping_registry = MappingRegistry(list(mapping))
    graph = build_dependency_graph(objects)
    batches = graph.topological_batches()

    table = Table(title="Object Assessment")
    table.add_column("Type")
    table.add_column("Name")
    table.add_column("Schema")
    table.add_column("Size (bytes)")
    for obj in objects:
        table.add_row(obj.object_type, obj.name, obj.schema or "", str(obj.file_size))
    console.print(table)

    rprint(f"\n[bold]Total:[/bold] {len(objects)} objects in {len(batches)} dependency layers")
    rprint(f"[bold]Cycles:[/bold] {len(graph.cycles)} circular dependency groups")
    unmapped = mapping_registry.get_unmapped_report()
    rprint(f"[bold]Unmapped identifiers:[/bold] {len(unmapped)}")


if __name__ == "__main__":
    main()
