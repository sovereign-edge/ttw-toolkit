"""CLI smoke test: every command runs against a temp data directory. No network."""

from __future__ import annotations

import pytest
from click.testing import CliRunner
from ttw_cite import cli
from ttw_cite.core import CitationTracer
from ttw_cite.providers.local import LocalProvider

from ttw_core import store
from ttw_core.testing import FakeSleep, html_response, make_fetcher

from .conftest import NOW, ORIGIN, fx

PICKUP_A = "https://pickup-a.test/ai-hallucination-almost-started-a-war"


@pytest.fixture
def runner(data_dir, monkeypatch):
    routes = {
        ORIGIN: html_response(fx("origin_cnn.html")),
        PICKUP_A: html_response(fx("link_page.html")),
        "https://blocked.test/x": html_response(b"no", status=403),
    }
    for host in ("www.cnn.com", "pickup-a.test", "blocked.test"):
        routes[f"https://{host}/robots.txt"] = html_response(b"User-agent: *\nAllow: /\n")
    fetcher = make_fetcher(routes, sleep=FakeSleep(), now=lambda: NOW)

    def make() -> CitationTracer:
        conn = store.connect(data_dir / "ttw.db")
        return CitationTracer(
            conn=conn,
            fetcher=fetcher,
            data_dir=data_dir,
            now=NOW,
            providers=[LocalProvider(conn, data_dir)],
        )

    monkeypatch.setattr(cli, "CitationTracer", make)
    return CliRunner()


def test_cli_flow(runner, data_dir, tmp_path):
    r = runner.invoke(cli.main, ["cases"])
    assert r.exit_code == 0 and "no cases" in r.output
    r = runner.invoke(cli.main, ["providers"])
    assert r.exit_code == 0 and "local: available" in r.output
    r = runner.invoke(cli.main, ["new", "c", "--title", "T", "--origin", ORIGIN])
    assert r.exit_code == 0, r.output
    assert "origin #1 CNN: capture" in r.output and "US military nearly boarded" in r.output
    r = runner.invoke(cli.main, ["new", "bad slug", "--title", "T", "--origin", ORIGIN])
    assert r.exit_code != 0 and "slug" in r.output
    r = runner.invoke(cli.main, ["add", "c", PICKUP_A, "--note", "hand"])
    assert r.exit_code == 0 and "candidate #1 pickup-a.test (manual) registered" in r.output
    r = runner.invoke(cli.main, ["add", "c", "https://blocked.test/x"])
    assert r.exit_code == 0
    r = runner.invoke(cli.main, ["add", "missing", PICKUP_A])
    assert r.exit_code != 0 and "no case" in r.output
    r = runner.invoke(cli.main, ["discover", "c", "--providers", "local", "--outlinks-depth", "0"])
    assert r.exit_code == 0 and "local: 0 candidates" in r.output
    r = runner.invoke(cli.main, ["capture", "c"])
    assert (
        r.exit_code == 0 and "captured 1, refused 1" in r.output and "ttw-cite import c" in r.output
    )
    saved = tmp_path / "saved.html"
    saved.write_bytes(fx("attribution_en.html"))
    r = runner.invoke(cli.main, ["import", "c", "https://blocked.test/x", str(saved)])
    assert r.exit_code == 0 and "imported" in r.output
    r = runner.invoke(cli.main, ["analyse", "c"])
    assert r.exit_code == 0, r.output
    assert "Citation edges are confirmed" in r.output
    assert "2 analysed: 1 link, 0 headline, 2 attribution, 0 retell; 0 excluded" in r.output
    r = runner.invoke(cli.main, ["show", "c"])
    assert r.exit_code == 0 and "gen 1 #1 pickup-a.test" in r.output
    r = runner.invoke(cli.main, ["graph", "c"])
    assert r.exit_code == 0 and "## Generation tree" in r.output and "written to" in r.output
    assert (data_dir / "reports" / "citation-tracer" / "2026-09-24_c-graph.md").exists()
    assert (data_dir / "reports" / "citation-tracer" / "2026-09-24_c-edges.csv").exists()
    r = runner.invoke(cli.main, ["report", "c"])
    assert (
        r.exit_code == 0 and (data_dir / "reports" / "citation-tracer" / "2026-09-24_c.md").exists()
    )
    r = runner.invoke(cli.main, ["add-origin", "c", ORIGIN, "--outlet-alias", "Cable News"])
    assert r.exit_code == 0 and "origin #1 CNN" in r.output
    r = runner.invoke(cli.main, ["cases"])
    assert "c: T; 1 origins, 2 candidates, 2 confirmed, max generation 1" in r.output
    r = runner.invoke(cli.main, ["report", "missing"])
    assert r.exit_code != 0
