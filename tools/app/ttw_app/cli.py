"""ttw-app: start the local web app and open it in the browser."""

from __future__ import annotations

import threading
import webbrowser

import click
import uvicorn

from ttw_app import __version__
from ttw_core import envfile


@click.command()
@click.version_option(__version__, prog_name="ttw-app")
@click.option("--host", default="127.0.0.1", show_default=True, help="Bind address. Keep it local.")
@click.option("--port", default=8765, show_default=True, type=int)
@click.option("--no-browser", is_flag=True, help="Do not open a browser tab.")
@click.option("--reload", is_flag=True, help="Auto-reload on code changes (development).")
def main(host: str, port: int, no_browser: bool, reload: bool) -> None:
    """Serve the TTW toolkit web app on localhost."""
    # the same .env the scheduled runner reads, so the opsec expectations and research
    # credentials mean the same thing in the app (keys already set are left alone)
    envfile.load_repo_env()
    url = f"http://{host}:{port}/"
    if not no_browser:
        threading.Timer(1.0, lambda: webbrowser.open(url)).start()
    click.echo(f"ttw-app {__version__} at {url} (Ctrl+C to stop)")
    uvicorn.run("ttw_app.main:app", host=host, port=port, reload=reload, log_level="warning")


if __name__ == "__main__":
    main()
