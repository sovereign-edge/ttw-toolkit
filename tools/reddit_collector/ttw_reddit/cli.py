import click


@click.group()
def main() -> None:
    """Reddit thread and search collector with score snapshots and anonymised reports."""


if __name__ == "__main__":
    main()
