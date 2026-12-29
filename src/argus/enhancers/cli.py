"""Typer command for installed and built-in enhancement backends."""
from __future__ import annotations

import json
from pathlib import Path

import typer

from .episode import enhance_episode


def enhance(episode_dir: Path, out: Path = typer.Option(..., "--out"),
            backend: str = typer.Option("identity", help="identity, dryrun_grade, cosmos_transfer or plugin"), seed: int = 0,
            control_weights: str = typer.Option("{}", help="JSON map of control names to weights."),
            options: str = typer.Option("{}", help='Backend JSON, e.g. {"preset":"daylight_natural","num_gpus":1}.')) -> None:
    """Publish a derived episode without changing the source RGB or controls."""
    try:
        weights, config = json.loads(control_weights), json.loads(options)
        if not isinstance(weights, dict) or not isinstance(config, dict):
            raise ValueError("control weights and options must be JSON objects")
        result = enhance_episode(episode_dir, out, backend, seed, control_weights=weights, options=config)
    except (OSError, ValueError, ImportError, RuntimeError) as exc:
        typer.echo(f"Enhancement failed: {exc}", err=True)
        raise typer.Exit(2) from exc
    typer.echo(str(result))
