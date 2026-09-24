from click.testing import CliRunner
from ttw_trace.cli import main

from .conftest import ORIGIN, fx


def test_cli_offline_flow_with_imported_origin(data_dir, tmp_path):
    saved = tmp_path / "origin.html"
    saved.write_bytes(fx("origin_cnn.html"))
    runner = CliRunner()
    r = runner.invoke(main, ["new", ORIGIN, "--slug", "ai-ship", "--import", str(saved)])
    assert r.exit_code == 0, r.output
    assert "claims extracted" in r.output
    r = runner.invoke(main, ["cases"])
    assert "ai-ship" in r.output and "claims=" in r.output
    r = runner.invoke(main, ["providers"])
    assert "gdelt: available" in r.output and "newsapi: unavailable" in r.output
    r = runner.invoke(main, ["ledger", "ai-ship"])
    assert r.exit_code == 0 and "compared 0 pickups" in r.output
    r = runner.invoke(main, ["timeline", "ai-ship"])
    assert r.exit_code == 0 and "ai-ship-timeline.csv" in r.output
    r = runner.invoke(main, ["report", "ai-ship"])
    assert r.exit_code == 0 and (data_dir / "reports" / "propagation-tracer").exists()
    r = runner.invoke(main, ["ledger", "missing"])
    assert r.exit_code != 0 and "no case" in r.output
