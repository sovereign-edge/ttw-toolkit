import click


@click.group()
def main() -> None:
    """Story propagation tracer and mutation ledger over GDELT with deterministic spaCy claim extraction."""


if __name__ == "__main__":
    main()
