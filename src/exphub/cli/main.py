"""Typer CLI entrypoint for ExpHub (`exphub`)."""

from __future__ import annotations

import json
import sys
from dataclasses import asdict
from pathlib import Path
from typing import Literal, Optional

import typer

from exphub.core.config import (
    EmbedderMode,
    ExpHubConfig,
    SchemaProfile,
    default_config_path,
    default_data_dir,
    detect_repository_layout,
    load_config,
    normalize_path,
    save_config,
)
from exphub.core.indexer import reindex_repository
from exphub.core.search import HybridSearchEngine
from exphub.core.store import ExpHubStore
from exphub.mcp.server import run_mcp_server

app = typer.Typer(
    name="exphub",
    help="ExpHub: Local-first personal experience & guidance engine for coding harnesses.",
    no_args_is_help=True,
)


def _configure_utf8_io() -> None:
    """Prevent Windows GBK console encoding errors on Chinese Markdown titles."""
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if callable(reconfigure):
            try:
                reconfigure(encoding="utf-8", errors="replace")
            except Exception:
                pass


def _load_effective_config(
    config_path: Path | None,
    mode_override: EmbedderMode | None = None,
) -> ExpHubConfig:
    cfg = load_config(config_path)
    if mode_override is not None:
        cfg.embedder.mode = mode_override
    return cfg


@app.command()
def init(
    repo: Path = typer.Option(..., "--repo", "-r", help="Path to your Git + Markdown experience repo."),
    db: Optional[Path] = typer.Option(None, "--db", help="Optional custom SQLite index path."),
    mode: EmbedderMode = typer.Option("none", "--mode", "-m", help="Default embedder mode: none, local, or api."),
    profile: Optional[SchemaProfile] = typer.Option(
        None,
        "--profile",
        "-p",
        help="Optional schema profile override: generic or zh-natural (auto-detected if omitted).",
    ),
    config: Optional[Path] = typer.Option(None, "--config", "-c", help="Path to config.toml."),
) -> None:
    """Initialize ExpHub configuration with automatic repository layout detection."""
    _configure_utf8_io()
    resolved_repo = normalize_path(repo)
    if not resolved_repo.exists() or not resolved_repo.is_dir():
        typer.secho(f"Error: repository directory does not exist: {resolved_repo}", fg=typer.colors.RED, err=True)
        raise typer.Exit(code=1)

    detected = detect_repository_layout(resolved_repo)
    db_path = normalize_path(db) if db else (default_data_dir() / "index.db")
    cfg = ExpHubConfig(
        repo_path=str(resolved_repo),
        db_path=str(db_path),
        schema_profile=profile or detected.schema_profile,
        experience_dirs=detected.experience_dirs,
        template_dirs=detected.template_dirs,
    )
    cfg.embedder.mode = mode
    saved_path = save_config(cfg, config)

    typer.secho(f"Initialized ExpHub config: {saved_path}", fg=typer.colors.GREEN)
    typer.echo(f"  repo_path       : {cfg.repo_path}")
    typer.echo(f"  db_path         : {cfg.db_path}")
    typer.echo(f"  schema_profile  : {cfg.schema_profile} ({detected.reason})")
    typer.echo(f"  experience_dirs : {cfg.experience_dirs}")
    typer.echo(f"  template_dirs   : {cfg.template_dirs}")
    typer.echo(f"  embedder.mode   : {cfg.embedder.mode}")
    typer.echo("Next step: run `exphub reindex` to build the local index.")


@app.command()
def reindex(
    force: bool = typer.Option(False, "--force", "-f", help="Force re-parse and re-embed all files."),
    mode: Optional[EmbedderMode] = typer.Option(None, "--mode", "-m", help="Override embedder mode for this run."),
    config: Optional[Path] = typer.Option(None, "--config", "-c", help="Path to config.toml."),
) -> None:
    """Incrementally index Markdown files from the experience repository into SQLite."""
    _configure_utf8_io()
    cfg = _load_effective_config(config, mode_override=mode)
    with ExpHubStore(cfg.resolved_db_path()) as store:
        result = reindex_repository(cfg, store, force=force)

    typer.secho(
        f"Reindex complete in {result.latency_ms} ms "
        f"(total={result.total_files}, added={result.added}, updated={result.updated}, "
        f"unchanged={result.unchanged}, removed={result.removed}, embedded={result.embedded}, "
        f"mode={result.embed_mode})",
        fg=typer.colors.GREEN,
    )
    if result.embed_warning:
        typer.secho(f"Warning: {result.embed_warning}", fg=typer.colors.YELLOW, err=True)


@app.command()
def search(
    query: str = typer.Argument(..., help="Search query (Chinese/English/error codes)."),
    top_k: int = typer.Option(5, "--top-k", "-k", min=1, max=20, help="Maximum hits to return."),
    category: Optional[str] = typer.Option(None, "--category", help="Filter by experience category."),
    all_kinds: bool = typer.Option(False, "--all-kinds", help="Include index, template, and meta docs."),
    mode: Optional[EmbedderMode] = typer.Option(None, "--mode", "-m", help="Override embedder mode."),
    as_json: bool = typer.Option(False, "--json", help="Output structured JSON."),
    config: Optional[Path] = typer.Option(None, "--config", "-c", help="Path to config.toml."),
) -> None:
    """Search experiences and print progressive-disclosure summary cards."""
    _configure_utf8_io()
    cfg = _load_effective_config(config, mode_override=mode)
    doc_kinds = None if all_kinds else ("experience",)

    with ExpHubStore(cfg.resolved_db_path()) as store:
        engine = HybridSearchEngine(cfg, store)
        try:
            response = engine.search(
                query,
                top_k=top_k,
                doc_kinds=doc_kinds,
                category=category,
                harness="cli",
            )
        finally:
            engine.close()

    if as_json:
        typer.echo(
            json.dumps(
                {
                    "query": response.query,
                    "mode_used": response.mode_used,
                    "fallback_reason": response.fallback_reason,
                    "latency_ms": response.latency_ms,
                    "hits": [asdict(hit) for hit in response.hits],
                },
                ensure_ascii=False,
                indent=2,
            )
        )
        return

    typer.echo(
        f"Query: {response.query!r} | mode={response.mode_used} | "
        f"hits={len(response.hits)} | {response.latency_ms} ms"
    )
    if response.fallback_reason:
        typer.secho(f"Note: {response.fallback_reason}", fg=typer.colors.YELLOW)

    if not response.hits:
        typer.echo("No matching entries found.")
        return

    for idx, hit in enumerate(response.hits, start=1):
        typer.echo("")
        typer.secho(f"[{idx}] {hit.title}", fg=typer.colors.CYAN, bold=True)
        typer.echo(
            f"    id={hit.doc_id} | category={hit.category} | status={hit.verification_status} | "
            f"sources={','.join(hit.match_sources)} | score={hit.score}"
        )
        if hit.summary:
            typer.echo(f"    摘要: {hit.summary}")
        if hit.conditions:
            typer.echo(f"    条件: {hit.conditions}")
        if hit.source_line:
            typer.echo(f"    来源: {hit.source_line}")


@app.command()
def show(
    entry_id: str = typer.Argument(..., help="Document ID or relative POSIX path."),
    config: Optional[Path] = typer.Option(None, "--config", "-c", help="Path to config.toml."),
) -> None:
    """Display the full Markdown content of an experience entry."""
    _configure_utf8_io()
    cfg = _load_effective_config(config)
    with ExpHubStore(cfg.resolved_db_path()) as store:
        doc = store.get_document(entry_id)
        if doc is None:
            typer.secho(f"Error: entry not found: {entry_id}", fg=typer.colors.RED, err=True)
            raise typer.Exit(code=1)
        store.record_telemetry(harness="cli", event_type="detail_read", doc_id=doc.doc_id, outcome="found")

    typer.echo(doc.content)


@app.command()
def status(
    config: Optional[Path] = typer.Option(None, "--config", "-c", help="Path to config.toml."),
) -> None:
    """Show ExpHub configuration and SQLite index statistics."""
    _configure_utf8_io()
    cfg_path = normalize_path(config) if config else default_config_path()
    cfg = _load_effective_config(config)

    typer.echo(f"Config path     : {cfg_path} ({'exists' if cfg_path.exists() else 'default/not saved'})")
    typer.echo(f"Repo path       : {cfg.repo_path or '(not configured)'}")
    typer.echo(f"DB path         : {cfg.db_path}")
    typer.echo(f"Schema profile  : {cfg.schema_profile} (experience_dirs={cfg.experience_dirs})")
    typer.echo(f"Embedder mode   : {cfg.embedder.mode}")

    db_file = cfg.resolved_db_path()
    if not db_file.exists():
        typer.echo("Index status  : not built yet (run `exphub reindex`).")
        return

    with ExpHubStore(db_file) as store:
        stats = store.get_stats()

    typer.echo(json.dumps(stats, ensure_ascii=False, indent=2))


@app.command("serve-mcp")
def serve_mcp(
    transport: Literal["stdio", "streamable-http"] = typer.Option(
        "stdio",
        "--transport",
        "-t",
        help="MCP transport protocol: stdio (default) or streamable-http.",
    ),
    host: str = typer.Option("127.0.0.1", "--host", help="Bind host for streamable-http transport."),
    port: int = typer.Option(8765, "--port", help="Bind port for streamable-http transport."),
    default_harness: Optional[str] = typer.Option(
        None,
        "--default-harness",
        "-H",
        help="Default harness label for telemetry when callers omit `harness` (e.g. codex, antigravity).",
    ),
    config: Optional[Path] = typer.Option(None, "--config", "-c", help="Path to config.toml."),
) -> None:
    """Start the ExpHub MCPServer for Codex, Antigravity, or other MCP clients."""
    run_mcp_server(
        config_path=config,
        transport=transport,
        host=host,
        port=port,
        default_harness=default_harness,
    )


if __name__ == "__main__":
    app()
