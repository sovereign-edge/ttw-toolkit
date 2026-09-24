import click


@click.group()
def main() -> None:
    """Bluesky keyword and account monitor with engagement time series and daily digest."""


if __name__ == "__main__":
    main()
