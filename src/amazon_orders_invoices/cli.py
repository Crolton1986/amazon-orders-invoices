"""Command-line entry point."""

from __future__ import annotations

import typer

from amazon_orders_invoices import __version__, browser
from amazon_orders_invoices.config import Settings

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
    start_url: str = typer.Option(browser.ORDER_HISTORY, help="Page to open first."),
) -> None:
    """Record HTML + screenshots of every Amazon page you visit, for mapping the site."""
    out = browser.discover(Settings.from_env(), start_url)
    typer.echo(f"Discovery saved to {out}")
