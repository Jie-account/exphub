"""Typer CLI entrypoint for ExpHub (`exphub`)."""

from __future__ import annotations

import json
import shutil
import sys
from dataclasses import asdict
from pathlib import Path
from typing import Literal, Optional

import typer

from exphub.adapters import create_default_registry
from exphub.core.config import (
    EmbedderMode,
    ExpHubConfig,
    LintConfig,
    LintPreset,
    default_config_path,
    default_data_dir,
    default_repo_config_path,
    detect_repository_layout,
    load_config,
    load_repo_config_raw,
    normalize_path,
    onboarding_ignore_rules,
    save_config,
)
from exphub.core.guidance import (
    GuidanceCategory,
    GuidanceRule,
    collect_compiled_guidance,
    init_guidance_book,
    load_guidance_book,
    remove_guidance_rule,
    save_guidance_book,
    toggle_guidance_rule,
    upsert_guidance_rule,
)
from exphub.core.indexer import reindex_repository
from exphub.core.linter import resolve_rule_plan, run_lint
from exphub.core.search import HybridSearchEngine
from exphub.core.store import ExpHubStore
from exphub.core.watcher import sync_repository_if_dirty
from exphub.core.telemetry import summarize_telemetry
from exphub.core.templates import entry_template_as_dict, render_entry_template
from exphub.desktop import install_desktop_shortcuts, launch_desktop_client, resolve_desktop_config_path
from exphub.desktop.launcher import DesktopBackend
from exphub.desktop.shortcut import ShortcutLocation
from exphub.mcp.server import run_mcp_server
from exphub.web import create_web_app

app = typer.Typer(
    name="exphub",
    help="ExpHub: Local-first personal experience & guidance engine for coding harnesses.",
    no_args_is_help=True,
)
guidance_app = typer.Typer(
    name="guidance",
    help="Manage centralized personal guidance rules (<repo>/.exphub/guidance.toml).",
    no_args_is_help=True,
)
app.add_typer(guidance_app, name="guidance")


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


def _resolve_exphub_command() -> str:
    """解析当前环境对应的 exphub CLI 绝对路径，供 MCP 接入配置生成复用。"""
    candidate = Path(sys.argv[0])
    if candidate.exists() and "exphub" in candidate.name.lower():
        return str(candidate.resolve())
    exe_name = "exphub.exe" if sys.platform == "win32" else "exphub"
    venv_exe = Path(sys.executable).parent / exe_name
    if venv_exe.exists():
        return str(venv_exe.resolve())
    located = shutil.which(exe_name) or shutil.which("exphub")
    if located:
        return str(Path(located).resolve())
    return "exphub"


@app.command()
def init(
    repo: Path = typer.Option(..., "--repo", "-r", help="Path to your Git + Markdown experience repo."),
    db: Optional[Path] = typer.Option(None, "--db", help="Optional custom SQLite index path."),
    mode: EmbedderMode = typer.Option("none", "--mode", "-m", help="Default embedder mode: none, local, or api."),
    experience_root: Optional[str] = typer.Option(
        None,
        "--experience-root",
        help="Optional single canonical directory holding all and only experience entries (enables 1-level categories).",
    ),
    template_root: Optional[str] = typer.Option(
        None,
        "--template-root",
        help="Optional single canonical directory holding all and only reusable templates (enables 1-level categories).",
    ),
    experience_dir: Optional[list[str]] = typer.Option(
        None,
        "--experience-dir",
        help="Optional auxiliary directory auto-tagged as experience when --experience-root is unset (repeatable).",
    ),
    template_dir: Optional[list[str]] = typer.Option(
        None,
        "--template-dir",
        help="Optional auxiliary directory auto-tagged as template when --template-root is unset (repeatable).",
    ),
    no_experience_categories: bool = typer.Option(
        False,
        "--no-experience-categories",
        help="Disable subfolder-based categories even when experience_root is configured.",
    ),
    no_template_categories: bool = typer.Option(
        False,
        "--no-template-categories",
        help="Disable subfolder-based categories even when template_root is configured.",
    ),
    lint_preset: Optional[LintPreset] = typer.Option(
        None,
        "--lint-preset",
        help="Optional legacy lint preset: none (default, all rules OFF), generic, or zh-k-rules.",
    ),
    config: Optional[Path] = typer.Option(None, "--config", "-c", help="Path to config.toml."),
) -> None:
    """Initialize ExpHub configuration (inherits `<repo>/.exphub/repo.toml` automatically when present)."""
    _configure_utf8_io()
    resolved_repo = normalize_path(repo)
    if not resolved_repo.exists() or not resolved_repo.is_dir():
        typer.secho(f"Error: repository directory does not exist: {resolved_repo}", fg=typer.colors.RED, err=True)
        raise typer.Exit(code=1)

    detected = detect_repository_layout(resolved_repo)
    existing_repo_raw = load_repo_config_raw(resolved_repo)
    ignore_rules = onboarding_ignore_rules(resolved_repo, existing_repo_raw, config)
    db_path = normalize_path(db) if db else (default_data_dir() / "index.db")

    has_explicit_override = any(
        x is not None
        for x in (experience_root, experience_dir, template_root, template_dir, lint_preset)
    ) or no_experience_categories or no_template_categories

    if existing_repo_raw is not None and not has_explicit_override:
        # Seamless clone-and-use on a new machine: inherit portable `.exphub/repo.toml` intact
        base_fields = {
            "repo_path": str(resolved_repo),
            "db_path": str(db_path),
            **{k: v for k, v in existing_repo_raw.items() if k != "repo_path" and k != "db_path"},
            **ignore_rules,
        }
        cfg = ExpHubConfig.model_validate(base_fields)
        cfg.embedder.mode = mode
        saved_path = save_config(cfg, config)
    else:
        if experience_root is not None:
            final_exp_root = experience_root.strip()
            final_exp_dirs: list[str] = []
        elif experience_dir is not None:
            final_exp_root = ""
            final_exp_dirs = [d.strip().replace("\\", "/").strip("/") or "." for d in experience_dir if d.strip()]
        else:
            final_exp_root = detected.experience_root
            final_exp_dirs = detected.experience_dirs

        if template_root is not None:
            final_tpl_root = template_root.strip()
            final_tpl_dirs: list[str] = []
        elif template_dir is not None:
            final_tpl_root = ""
            final_tpl_dirs = [d.strip().replace("\\", "/").strip("/") for d in template_dir if d.strip()]
        else:
            final_tpl_root = detected.template_root
            final_tpl_dirs = detected.template_dirs

        cfg = ExpHubConfig(
            repo_path=str(resolved_repo),
            db_path=str(db_path),
            experience_root=final_exp_root,
            template_root=final_tpl_root,
            experience_categories_enabled=not no_experience_categories,
            template_categories_enabled=not no_template_categories,
            experience_dirs=final_exp_dirs,
            template_dirs=final_tpl_dirs,
            meta_files=detected.meta_files,
            **ignore_rules,
            lint=LintConfig(preset=lint_preset or "none"),
        )
        cfg.embedder.mode = mode
        saved_path = save_config(cfg, config)

    specs, _ = resolve_rule_plan(cfg)
    active_lint_cnt = sum(1 for s in specs if s.enabled)
    repo_cfg_file = default_repo_config_path(resolved_repo)

    typer.secho(f"Initialized ExpHub config: {saved_path}", fg=typer.colors.GREEN)
    typer.echo(f"  repo_path       : {cfg.repo_path} ({detected.reason})")
    typer.echo(f"  repo_config     : {repo_cfg_file} ({'active' if repo_cfg_file.exists() else 'local-only'})")
    typer.echo(f"  db_path         : {cfg.db_path}")
    typer.echo(f"  lint rules      : {active_lint_cnt} / {len(specs)} enabled")
    typer.echo(f"  experience_root : {cfg.experience_root or '(none)'} (categories={cfg.effective_experience_categories_enabled()})")
    typer.echo(f"  template_root   : {cfg.template_root or '(none)'} (categories={cfg.effective_template_categories_enabled()})")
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
    kind: Optional[str] = typer.Option(
        None,
        "--kind",
        help="Filter by document kind: experience, template, meta, or unclassified.",
    ),
    all_kinds: bool = typer.Option(False, "--all-kinds", help="Include all document kinds."),
    mode: Optional[EmbedderMode] = typer.Option(None, "--mode", "-m", help="Override embedder mode."),
    as_json: bool = typer.Option(False, "--json", help="Output structured JSON."),
    config: Optional[Path] = typer.Option(None, "--config", "-c", help="Path to config.toml."),
) -> None:
    """Search experiences, reusable templates, and unclassified docs."""
    _configure_utf8_io()
    cfg = _load_effective_config(config, mode_override=mode)
    cleaned_kind = (kind or "").strip().lower()
    if cleaned_kind == "index":
        cleaned_kind = "meta"
    if all_kinds:
        doc_kinds: tuple[str, ...] | None = None
    elif cleaned_kind in ("experience", "template", "meta", "unclassified"):
        doc_kinds = (cleaned_kind,)
    else:
        doc_kinds = ("experience", "template", "unclassified")

    with ExpHubStore(cfg.resolved_db_path()) as store:
        sync_repository_if_dirty(cfg, store)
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
        if hit.matched_heading:
            typer.echo(f"    章节: {hit.matched_heading}")
        if hit.matched_snippet:
            typer.echo(f"    片段: {hit.matched_snippet}")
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
        sync_repository_if_dirty(cfg, store)
        doc = store.get_document(entry_id)
        if doc is None:
            typer.secho(f"Error: entry not found: {entry_id}", fg=typer.colors.RED, err=True)
            raise typer.Exit(code=1)
        store.record_telemetry(harness="cli", event_type="detail_read", doc_id=doc.doc_id, outcome="found")

    typer.echo(doc.content)


@app.command()
def lint(
    target: Optional[str] = typer.Option(None, "--target", "-t", help="Optional relative file or subfolder to scope checks."),
    no_reindex: bool = typer.Option(False, "--no-reindex", help="Skip incremental reindex before linting."),
    as_json: bool = typer.Option(False, "--json", help="Output structured JSON report."),
    config: Optional[Path] = typer.Option(None, "--config", "-c", help="Path to config.toml."),
) -> None:
    """Validate the experience repository against configured dynamic lint rules."""
    _configure_utf8_io()
    cfg = _load_effective_config(config)
    with ExpHubStore(cfg.resolved_db_path()) as store:
        if not no_reindex and cfg.repo_path:
            reindex_repository(cfg, store)
        report = run_lint(cfg, store, target_path=target)

    if as_json:
        typer.echo(
            json.dumps(
                {
                    "passed": report.passed,
                    "preset": report.preset,
                    "active_rule_count": report.active_rule_count,
                    "total_rule_count": report.total_rule_count,
                    "total_documents_checked": report.total_documents_checked,
                    "error_count": report.error_count,
                    "warning_count": report.warning_count,
                    "info_count": report.info_count,
                    "latency_ms": report.latency_ms,
                    "skipped_rules": report.skipped_rules,
                    "findings": [asdict(f) for f in report.findings],
                },
                ensure_ascii=False,
                indent=2,
            )
        )
    else:
        if report.active_rule_count == 0:
            typer.secho(
                f"Lint IDLE in {report.latency_ms} ms "
                f"(active_rules=0/{report.total_rule_count}, checked={report.total_documents_checked}) — "
                "enable rules in `.exphub/repo.toml`, `config.toml`, or Desktop UI.",
                fg=typer.colors.YELLOW,
                bold=True,
            )
        else:
            status_color = typer.colors.GREEN if report.passed else typer.colors.RED
            typer.secho(
                f"Lint {'PASSED' if report.passed else 'FAILED'} in {report.latency_ms} ms "
                f"(active_rules={report.active_rule_count}/{report.total_rule_count}, checked={report.total_documents_checked}, "
                f"errors={report.error_count}, warnings={report.warning_count}, info={report.info_count})",
                fg=status_color,
                bold=True,
            )
        for rule_id, reason in report.skipped_rules.items():
            typer.secho(f"  [SKIP] {rule_id}: {reason}", fg=typer.colors.BRIGHT_BLACK)
        for finding in report.findings:
            color = (
                typer.colors.RED
                if finding.severity == "error"
                else (typer.colors.YELLOW if finding.severity == "warning" else typer.colors.CYAN)
            )
            typer.secho(
                f"  [{finding.severity.upper()}][{finding.rule_id}] {finding.doc_id}: {finding.message}",
                fg=color,
            )
            if finding.detail:
                typer.echo(f"      -> {finding.detail}")

    if not report.passed:
        raise typer.Exit(code=1)


@app.command()
def rules(
    as_json: bool = typer.Option(False, "--json", help="Output structured JSON rule plan."),
    config: Optional[Path] = typer.Option(None, "--config", "-c", help="Path to config.toml."),
) -> None:
    """List all built-in and custom lint rules along with their effective status."""
    _configure_utf8_io()
    cfg = _load_effective_config(config)
    specs, _ = resolve_rule_plan(cfg)
    active_cnt = sum(1 for s in specs if s.enabled)

    if as_json:
        typer.echo(
            json.dumps(
                {
                    "preset": cfg.lint.preset,
                    "active_rule_count": active_cnt,
                    "total_rule_count": len(specs),
                    "rules": [asdict(s) for s in specs],
                },
                ensure_ascii=False,
                indent=2,
            )
        )
        return

    typer.echo(f"Lint rules: {active_cnt} / {len(specs)} enabled (preset={cfg.lint.preset})")
    for spec in specs:
        state = "ON " if spec.enabled else "OFF"
        color = typer.colors.GREEN if spec.enabled else typer.colors.BRIGHT_BLACK
        thresh = f" threshold={spec.threshold}" if spec.threshold is not None else ""
        typer.secho(
            f"  [{state}] {spec.rule_id:<30} sev={spec.severity:<7} "
            f"src={spec.source:<12}{thresh}",
            fg=color,
        )
        typer.echo(f"        {spec.description}")


@app.command()
def template(
    as_json: bool = typer.Option(False, "--json", help="Output JSON guidance payload."),
    config: Optional[Path] = typer.Option(None, "--config", "-c", help="Path to config.toml."),
) -> None:
    """Print the unified Markdown entry template (or `.exphub/entry-template.md`) and active lint rules."""
    _configure_utf8_io()
    cfg = _load_effective_config(config)
    if as_json:
        typer.echo(json.dumps(entry_template_as_dict(cfg), ensure_ascii=False, indent=2))
        return

    guidance = render_entry_template(cfg)
    typer.secho(
        f"Template source: {guidance.template_source} | workflow_hint: {guidance.workflow_hint_source} | active_lint_rules={guidance.active_rule_count}",
        fg=typer.colors.CYAN,
        bold=True,
    )
    if guidance.experience_root:
        typer.echo(
            f"Experience root: {guidance.experience_root}/ (categories={guidance.experience_categories_enabled})"
        )
    else:
        typer.echo(f"Experience dirs: {guidance.experience_dirs}")
    typer.echo("")
    typer.echo(guidance.template_markdown.rstrip())
    typer.echo("\nActive lint rules:")
    if not guidance.active_rules:
        typer.echo("  (none enabled — configure rules in `.exphub/repo.toml`, `config.toml`, or Desktop UI)")
    for item in guidance.active_rules:
        typer.echo(f"  - [{item['severity']}] {item['rule_id']}: {item['description']}")
    typer.echo(f"\nWorkflow guidance ({guidance.workflow_hint_source}):")
    typer.echo(guidance.workflow_hint.rstrip())


@guidance_app.command("init")
def guidance_init(
    force: bool = typer.Option(False, "--force", "-f", help="Overwrite existing guidance.toml with starter rules."),
    config: Optional[Path] = typer.Option(None, "--config", "-c", help="Path to config.toml."),
) -> None:
    """Initialize starter personal guidance rules at `<repo>/.exphub/guidance.toml`."""
    _configure_utf8_io()
    cfg = _load_effective_config(config)
    g_path, created = init_guidance_book(cfg.resolved_guidance_path(), force=force)
    if created:
        typer.secho(f"Created starter guidance store: {g_path}", fg=typer.colors.GREEN)
    else:
        typer.secho(f"Guidance store already exists (unchanged): {g_path}", fg=typer.colors.YELLOW)


@guidance_app.command("list")
def guidance_list(
    harness: Optional[str] = typer.Option(None, "--harness", "-H", help="Filter rules targeting a harness."),
    show_all: bool = typer.Option(True, "--all/--enabled-only", help="Include disabled rules."),
    as_json: bool = typer.Option(False, "--json", help="Output structured JSON."),
    config: Optional[Path] = typer.Option(None, "--config", "-c", help="Path to config.toml."),
) -> None:
    """List personal guidance rules stored in guidance.toml."""
    _configure_utf8_io()
    cfg = _load_effective_config(config)
    g_path = cfg.resolved_guidance_path()
    book = load_guidance_book(g_path)

    filtered = []
    for rule in sorted(book.rules, key=lambda r: (r.priority, r.id)):
        if not show_all and not rule.enabled:
            continue
        if harness:
            h_low = harness.strip().lower()
            if "*" not in rule.targets and h_low not in rule.targets:
                continue
        filtered.append(rule)

    if as_json:
        typer.echo(
            json.dumps(
                {
                    "guidance_path": str(g_path),
                    "exists": g_path.exists(),
                    "settings": book.settings.model_dump(),
                    "rules": [r.model_dump() for r in filtered],
                },
                ensure_ascii=False,
                indent=2,
            )
        )
        return

    typer.echo(
        f"Guidance store: {g_path} ({'exists' if g_path.exists() else 'not initialized'}) | "
        f"builtin_workflow={book.settings.include_builtin_workflow} | rules={len(filtered)}"
    )
    for rule in filtered:
        state = "ON " if rule.enabled else "OFF"
        color = typer.colors.GREEN if rule.enabled else typer.colors.BRIGHT_BLACK
        typer.secho(
            f"  [{state}] p={rule.priority:<3} {rule.id:<28} [{rule.category:<8}] "
            f"targets={','.join(rule.targets)} — {rule.title}",
            fg=color,
        )


@guidance_app.command("add")
def guidance_add(
    rule_id: str = typer.Option(..., "--id", help="Unique rule ID, e.g. codex-no-over-defensive."),
    title: str = typer.Option(..., "--title", help="Concise rule title."),
    body: str = typer.Option(..., "--body", help="Rule guidance content."),
    category: GuidanceCategory = typer.Option("rule", "--category", help="rule (always-on) or workflow (on-demand)."),
    target: list[str] = typer.Option(["*"], "--target", "-t", help="Target harness (repeatable, default '*')."),
    tag: list[str] = typer.Option([], "--tag", help="Optional tag (repeatable)."),
    priority: int = typer.Option(50, "--priority", min=0, max=999, help="Sort priority (smaller first)."),
    config: Optional[Path] = typer.Option(None, "--config", "-c", help="Path to config.toml."),
) -> None:
    """Add or update a personal guidance rule in guidance.toml."""
    _configure_utf8_io()
    cfg = _load_effective_config(config)
    g_path = cfg.resolved_guidance_path()
    book = load_guidance_book(g_path)
    rule = GuidanceRule(
        id=rule_id,
        title=title,
        body=body,
        category=category,
        targets=target,
        tags=tag,
        priority=priority,
        enabled=True,
    )
    updated = upsert_guidance_rule(book, rule)
    save_guidance_book(updated, g_path)
    typer.secho(f"Saved guidance rule '{rule.id}' -> {g_path}", fg=typer.colors.GREEN)


@guidance_app.command("toggle")
def guidance_toggle(
    rule_id: str = typer.Argument(..., help="Rule ID to enable/disable."),
    config: Optional[Path] = typer.Option(None, "--config", "-c", help="Path to config.toml."),
) -> None:
    """Toggle a guidance rule's enabled status."""
    _configure_utf8_io()
    cfg = _load_effective_config(config)
    g_path = cfg.resolved_guidance_path()
    book = load_guidance_book(g_path)
    try:
        updated, rule = toggle_guidance_rule(book, rule_id)
    except KeyError as exc:
        typer.secho(f"Error: {exc}", fg=typer.colors.RED, err=True)
        raise typer.Exit(code=1)
    save_guidance_book(updated, g_path)
    typer.secho(f"Toggled '{rule.id}' -> enabled={rule.enabled}", fg=typer.colors.GREEN)


@guidance_app.command("remove")
def guidance_remove(
    rule_id: str = typer.Argument(..., help="Rule ID to remove."),
    config: Optional[Path] = typer.Option(None, "--config", "-c", help="Path to config.toml."),
) -> None:
    """Remove a guidance rule from guidance.toml."""
    _configure_utf8_io()
    cfg = _load_effective_config(config)
    g_path = cfg.resolved_guidance_path()
    book = load_guidance_book(g_path)
    updated, removed = remove_guidance_rule(book, rule_id)
    if not removed:
        typer.secho(f"Error: guidance rule not found: {rule_id}", fg=typer.colors.RED, err=True)
        raise typer.Exit(code=1)
    save_guidance_book(updated, g_path)
    typer.secho(f"Removed guidance rule '{rule_id}' from {g_path}", fg=typer.colors.GREEN)


@app.command()
def sync(
    harness: str = typer.Option("all", "--harness", "-H", help="Target harness adapter: codex, antigravity, or all."),
    project: Path = typer.Option(Path("."), "--project", "-p", help="Target project directory (when --scope project)."),
    scope: Literal["project", "user"] = typer.Option(
        "project",
        "--scope",
        "-s",
        help="Sync scope: 'project' (target --project dir) or 'user' (~/.codex, ~/.gemini/config).",
    ),
    tag: list[str] = typer.Option([], "--tag", help="Optional tag filter for guidance rules (repeatable)."),
    apply: bool = typer.Option(False, "--apply", help="Write compiled files to disk (defaults to dry-run preview)."),
    mcp_only: bool = typer.Option(False, "--mcp-only", help="Only print MCP client config snippets."),
    config: Optional[Path] = typer.Option(None, "--config", "-c", help="Path to config.toml."),
) -> None:
    """Compile and sync ExpHub personal guidance (`guidance.toml`) and MCP configs for harnesses."""
    _configure_utf8_io()
    registry = create_default_registry()
    available = registry.list_names()

    if harness == "all":
        target_names = available
    elif harness in available:
        target_names = [harness]
    else:
        typer.secho(
            f"Error: unknown harness '{harness}'. Available adapters: {', '.join(available)}",
            fg=typer.colors.RED,
            err=True,
        )
        raise typer.Exit(code=1)

    cfg = _load_effective_config(config)
    cfg_path = normalize_path(config) if config else default_config_path()
    command = _resolve_exphub_command()
    base_args = ["serve-mcp", "--config", str(cfg_path)]

    book = load_guidance_book(cfg.resolved_guidance_path())
    guidance_items = collect_compiled_guidance(book, tags=tag or None)

    for name in target_names:
        adapter = registry.get(name)
        if scope == "user":
            target_dir = (
                (Path.home() / ".codex").resolve()
                if adapter.name == "codex"
                else (
                    (Path.home() / ".gemini" / "config").resolve()
                    if adapter.name == "antigravity"
                    else Path.home().resolve()
                )
            )
        else:
            target_dir = normalize_path(project)

        typer.secho(f"=== Harness Adapter: {adapter.name} (scope={scope}) ===", fg=typer.colors.CYAN, bold=True)

        if not mcp_only:
            generated_files = adapter.compile_rules(guidance_items, target_dir)
            for gen in generated_files:
                if apply:
                    gen.target_path.parent.mkdir(parents=True, exist_ok=True)
                    gen.target_path.write_text(gen.content, encoding="utf-8")
                    typer.secho(f"  [WRITTEN] {gen.target_path} ({gen.description})", fg=typer.colors.GREEN)
                else:
                    typer.secho(f"  [DRY-RUN] Would write {gen.target_path} ({gen.description})", fg=typer.colors.YELLOW)
                    typer.echo(gen.content.rstrip())
                    typer.echo("")

        typer.secho(f"  [MCP Config Snippet for {adapter.name}]", fg=typer.colors.MAGENTA)
        typer.echo(adapter.format_mcp_config(command, base_args))
        typer.echo("")

    if not apply and not mcp_only:
        typer.echo("Tip: re-run with `--apply` to write compiled rule/skill files idempotently.")


@app.command()
def status(
    config: Optional[Path] = typer.Option(None, "--config", "-c", help="Path to config.toml."),
) -> None:
    """Show ExpHub configuration and SQLite index statistics."""
    _configure_utf8_io()
    cfg_path = normalize_path(config) if config else default_config_path()
    cfg = _load_effective_config(config)
    specs, _ = resolve_rule_plan(cfg)
    active_lint_cnt = sum(1 for s in specs if s.enabled)
    repo_cfg_status = "(not configured)"
    if cfg.repo_path.strip():
        rc = default_repo_config_path(cfg.resolved_repo_path())
        repo_cfg_status = f"{rc} ({'active' if rc.exists() else 'local-only'})"

    typer.echo(f"Config path     : {cfg_path} ({'exists' if cfg_path.exists() else 'default/not saved'})")
    typer.echo(f"Repo config     : {repo_cfg_status}")
    typer.echo(f"Repo path       : {cfg.repo_path or '(not configured)'}")
    typer.echo(f"DB path         : {cfg.db_path}")
    typer.echo(
        f"Experience dirs : experience_root={cfg.clean_experience_root() or '(none)'} "
        f"(categories={cfg.effective_experience_categories_enabled()}) | aux={cfg.experience_dirs}"
    )
    typer.echo(
        f"Template dirs   : template_root={cfg.clean_template_root() or '(none)'} "
        f"(categories={cfg.effective_template_categories_enabled()}) | aux={cfg.template_dirs}"
    )
    typer.echo(f"Lint rules      : {active_lint_cnt} / {len(specs)} enabled (custom_rules={len(cfg.lint.custom_rules)})")
    typer.echo(f"Embedder mode   : {cfg.embedder.mode}")

    db_file = cfg.resolved_db_path()
    if not db_file.exists():
        typer.echo("Index status  : not built yet (run `exphub reindex`).")
        return

    with ExpHubStore(db_file) as store:
        sync_repository_if_dirty(cfg, store)
        stats = store.get_stats()

    typer.echo(json.dumps(stats, ensure_ascii=False, indent=2))


@app.command("stats")
def stats_cmd(
    days: Optional[int] = typer.Option(None, "--days", "-d", min=1, help="Filter telemetry to the last N days."),
    harness: Optional[str] = typer.Option(None, "--harness", "-H", help="Filter telemetry by harness (e.g. codex)."),
    top_n: int = typer.Option(10, "--top-n", min=1, max=50, help="Number of top hit entries to display."),
    as_json: bool = typer.Option(False, "--json", help="Output structured JSON report."),
    config: Optional[Path] = typer.Option(None, "--config", "-c", help="Path to config.toml."),
) -> None:
    """Analyze telemetry: harness activity, top hits, adoption rate, and zombie entries."""
    _configure_utf8_io()
    cfg = _load_effective_config(config)
    with ExpHubStore(cfg.resolved_db_path()) as store:
        sync_repository_if_dirty(cfg, store)
        report = summarize_telemetry(store, days=days, harness=harness, top_n=top_n)

    if as_json:
        typer.echo(json.dumps(report.to_dict(), ensure_ascii=False, indent=2))
        return

    window_label = f"last {days} days" if days else "all time"
    harness_label = harness or "all harnesses"
    typer.secho(f"ExpHub Telemetry Summary ({window_label}, {harness_label})", fg=typer.colors.CYAN, bold=True)
    typer.echo(
        f"  Events       : {report.total_events} | by_type={report.by_event_type} | by_harness={report.by_harness}"
    )
    adoption = f"{report.adoption_rate * 100:.1f}%" if report.adoption_rate is not None else "n/a"
    typer.echo(
        f"  Coverage     : {report.active_experience_count}/{report.total_experience_count} "
        f"({report.coverage_rate * 100:.1f}%) | adoption_rate={adoption}"
    )
    typer.echo(
        f"  Latency      : search avg={report.avg_search_latency_ms} ms (p95={report.p95_search_latency_ms} ms) | "
        f"lint avg={report.avg_lint_latency_ms} ms"
    )

    if report.top_entries:
        typer.echo("\nTop Hit Experiences:")
        for idx, item in enumerate(report.top_entries, start=1):
            typer.echo(
                f"  [{idx}] {item.title} ({item.category}) — "
                f"search={item.search_hits}, detail={item.detail_reads}, adopted={item.feedback_positive}"
            )

    if report.flagged_entries:
        typer.secho("\nFlagged Entries (needs attention):", fg=typer.colors.YELLOW, bold=True)
        for item in report.flagged_entries:
            typer.echo(f"  - {item.doc_id} (attention_feedback={item.feedback_attention})")

    typer.echo(f"\nCold / Zombie Experiences (0 recorded hits): {len(report.zombie_entries)}")
    for z in report.zombie_entries[:10]:
        typer.echo(f"  - [{z.category}] {z.title} ({z.verification_status})")
    if len(report.zombie_entries) > 10:
        typer.echo(f"  ... and {len(report.zombie_entries) - 10} more (use --json for full list)")


@app.command("ui")
def ui_cmd(
    host: str = typer.Option("127.0.0.1", "--host", help="Local bind address."),
    port: int = typer.Option(8766, "--port", help="Local port for the Web dashboard."),
    no_browser: bool = typer.Option(False, "--no-browser", help="Do not open the browser automatically."),
    config: Optional[Path] = typer.Option(None, "--config", "-c", help="Path to config.toml."),
) -> None:
    """Launch the lightweight local Web dashboard on demand (cold-path zero model load)."""
    _configure_utf8_io()
    import uvicorn
    import webbrowser

    web_app, service, store = create_web_app(config_path=config)
    url = f"http://{host}:{port}"
    typer.secho(f"Starting ExpHub local dashboard at {url} (Ctrl+C to stop)", fg=typer.colors.GREEN)
    if not no_browser:
        try:
            webbrowser.open(url)
        except Exception:
            pass
    try:
        uvicorn.run(web_app, host=host, port=port, log_level="warning")
    finally:
        service.close()
        store.close()


@app.command("desktop")
def desktop_cmd(
    backend: DesktopBackend = typer.Option(
        "auto",
        "--backend",
        "-b",
        help="Desktop window backend: auto (pywebview -> Edge --app), webview, or edge.",
    ),
    port: int = typer.Option(8766, "--port", help="Preferred local loopback port."),
    no_tray: bool = typer.Option(
        False,
        "--no-tray",
        help="关闭系统托盘常驻模式（点击关闭按钮时直接退出进程）。",
    ),
    config: Optional[Path] = typer.Option(None, "--config", "-c", help="Path to config.toml."),
) -> None:
    """Launch the standalone ExpHub Desktop Client (single-instance, tray residency by default)."""
    _configure_utf8_io()
    code = launch_desktop_client(
        config_path=config,
        preferred_port=port,
        backend=backend,
        enable_tray=not no_tray,
    )
    if code != 0:
        raise typer.Exit(code=code)


@app.command("shortcut")
def shortcut_cmd(
    location: ShortcutLocation = typer.Option(
        "both",
        "--location",
        "-l",
        help="Where to install Windows shortcut(s): desktop, start-menu, or both.",
    ),
    output_dir: Optional[Path] = typer.Option(
        None,
        "--dir",
        help="Optional custom directory for the .lnk shortcut (overrides --location).",
    ),
    name: str = typer.Option("ExpHub", "--name", help="Shortcut display name."),
    config: Optional[Path] = typer.Option(None, "--config", "-c", help="Path to config.toml."),
) -> None:
    """Create a Windows .lnk desktop/Start Menu shortcut (with icon) for pinning to the taskbar."""
    _configure_utf8_io()
    resolved_cfg = resolve_desktop_config_path(config)
    try:
        created = install_desktop_shortcuts(
            config_path=resolved_cfg,
            location=location,
            custom_dir=output_dir,
            name=name,
        )
    except Exception as exc:
        typer.secho(f"Error creating shortcut: {exc}", fg=typer.colors.RED, err=True)
        raise typer.Exit(code=1)

    for lnk in created:
        typer.secho(f"Created shortcut: {lnk}", fg=typer.colors.GREEN)
    typer.echo("Tip: right-click the shortcut -> 'Pin to taskbar' (固定到任务栏) for 1-click access.")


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
