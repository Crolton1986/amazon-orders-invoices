"""Command-line entry point."""

from __future__ import annotations

from collections import Counter
from pathlib import Path

import typer

from amazon_orders_invoices import __version__, browser, filing
from amazon_orders_invoices.amazon_api import NotSignedInError
from amazon_orders_invoices.config import Settings
from amazon_orders_invoices.fetch import fetch as run_fetch
from amazon_orders_invoices.fetch import load_details, load_ledger
from amazon_orders_invoices.matching import match_payments
from amazon_orders_invoices.site import INVOICES_URL

app = typer.Typer(help="Fetch Amazon orders and invoices and file them into folders.")


@app.callback(invoke_without_command=True)
def main(
    ctx: typer.Context,
    version: bool = typer.Option(False, "--version", help="Show the version and exit."),
) -> None:
    if version:
        typer.echo(__version__)
        raise typer.Exit
    if ctx.invoked_subcommand is None:
        typer.echo(ctx.get_help())


@app.command()
def config() -> None:
    """Print the resolved settings."""
    settings = Settings.from_env()
    typer.echo(f"data_dir:      {settings.data_dir}")
    typer.echo(f"output_dir:    {settings.output_dir}")
    typer.echo(f"storage_state: {settings.storage_state_path}")
    typer.echo(f"headless:      {settings.headless}")


@app.command()
def login() -> None:
    """Sign in to Amazon in a visible browser and save the session for later runs."""
    path = browser.login(Settings.from_env())
    typer.echo(f"Session saved to {path}")


@app.command()
def discover(
    start_url: str = typer.Option(INVOICES_URL, help="Page to open first."),
) -> None:
    """Record HTML + screenshots of every Amazon page you visit, for mapping the site."""
    out = browser.discover(Settings.from_env(), start_url)
    typer.echo(f"Discovery saved to {out}")


@app.command()
def fetch(
    download: bool = typer.Option(True, help="Also download PDFs that are not on disk yet."),
    show: bool = typer.Option(
        False, "--show", help="Show the browser while it works (receipt PDFs are skipped)."
    ),
) -> None:
    """Pull every invoice, payment and credit memo, and download missing documents."""
    settings = Settings.from_env()
    if show:
        settings = Settings(settings.data_dir, settings.output_dir, False, settings.browser_path)
    try:
        result = run_fetch(settings, download=download, log=typer.echo)
    except NotSignedInError as exc:
        typer.echo(str(exc), err=True)
        raise typer.Exit(1) from exc

    counts = Counter(f"{e.kind.name.lower()}: {e.stage.value}" for e in result.entries)
    typer.echo("\nBy status:")
    for key, n in sorted(counts.items()):
        typer.echo(f"  {key:<28} {n}")

    matched = match_payments(result.entries, load_details(settings.documents_dir))
    typer.echo("\nPayments:")
    for m in matched.matches:
        flag = "ok" if m.balanced else f"MISMATCH (invoices total {m.invoiced_total})"
        refs = ", ".join(i.reference or "?" for i in m.invoices)
        typer.echo(f"  {m.payment.reference}  ${m.payment.amount}  -> {refs}  [{flag}]")
    if matched.unmatched_invoices:
        refs = ", ".join(i.reference or "?" for i in matched.unmatched_invoices)
        typer.echo(f"\nPaid invoices with no payment found: {refs}")

    typer.echo(f"\n{len(result.new_files)} new files in {settings.documents_dir}")
    for err in result.errors:
        typer.echo(f"  problem: {err}", err=True)


@app.command(name="file")
def file_documents(
    to: Path | None = typer.Option(
        None, "--to", help="Amazon folder to file into. Default: AOI_OUTPUT_DIR."
    ),
    apply: bool = typer.Option(
        False, "--apply", help="Make the changes. Without it, only show them."
    ),
) -> None:
    """Sort downloaded documents into Unpaid / Processing / Paid folders (uses the last fetch)."""
    settings = Settings.from_env()
    root = (to or settings.output_dir).expanduser()
    if not root.is_dir():
        typer.echo(f"Folder not found: {root}", err=True)
        typer.echo("Pass the Amazon folder with --to, or set AOI_OUTPUT_DIR in .env.", err=True)
        raise typer.Exit(1)
    if not settings.ledger_path.exists():
        typer.echo("Nothing fetched yet. Run: amazon-invoices fetch", err=True)
        raise typer.Exit(1)

    entries = load_ledger(settings)
    matched = match_payments(entries, load_details(settings.documents_dir))
    plan = filing.build_plan(root, settings.documents_dir, entries, matched)
    actions = filing.changes_only(plan.actions)

    if not actions:
        typer.echo("Everything is already filed.")
    for a in actions:
        typer.echo("  " + a.describe(root))
    if plan.missing:
        typer.echo(f"\nNo PDF on disk for: {', '.join(plan.missing)} (run fetch)", err=True)
    if actions and not apply:
        typer.echo(f"\n{len(actions)} changes planned. Run again with --apply to make them.")
    elif actions:
        filing.apply(actions)
        typer.echo(f"\nDone: {len(actions)} changes in {root}")
