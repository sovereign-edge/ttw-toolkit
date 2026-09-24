import click


@click.group()
def story_main() -> None:
    """Stories."""


@click.command()
def search_main() -> None:
    """Search."""
