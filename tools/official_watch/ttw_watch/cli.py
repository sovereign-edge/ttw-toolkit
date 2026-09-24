import click


@click.group()
def main() -> None:
    """Official source watcher: poll ministry, White House, Pentagon and State pages and feeds, alert on keywords, compare language editions."""


if __name__ == "__main__":
    main()
