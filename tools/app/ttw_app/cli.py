import click


@click.group()
def main() -> None:
    """Local web app over the whole toolkit: one page per tool, jobs, reports."""


if __name__ == "__main__":
    main()
