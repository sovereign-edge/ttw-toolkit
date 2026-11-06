# mcp (`ttw-mcp`)

A local MCP server that connects the toolkit to the Claude desktop app (and to any
other MCP client). Claude can then archive a page, diff it, pull Bluesky, watch public
Telegram channels, look up who hosts the outlets in a case, poll the official sources, search Reddit, trace a story, trace who cited an article and read every report, in a normal
chat, with the same evidence discipline as the command line tools.

The server speaks MCP over stdio. It never opens a network port, and all data stays
in the toolkit's `data/` directory on this machine.

## Connect it to the Claude desktop app

The app reads `~/Library/Application Support/Claude/claude_desktop_config.json`.
Add this entry (adjust the two paths if your `uv` or the repo live elsewhere), then
quit and reopen Claude:

```json
{
  "mcpServers": {
    "ttw-toolkit": {
      "command": "/Users/user/.local/bin/uv",
      "args": ["--directory", "/Users/user/claude/ttw-toolkit", "run", "ttw-mcp"]
    }
  }
}
```

After the restart, the connector appears under Settings, Connectors (or the tools
menu in a chat) as "ttw-toolkit" with 95 tools. Ask things like "was the CNN AI ship
article edited after publication?", "pull the ship-story set from Bluesky for the last
day and give me the digest", or "run the official sources and tell me if anything
matched".

Research credentials (Reddit, optional providers) are read from the environment the
app launches the server with. Since GUI apps do not read your shell profile, put them
in a `.env` file at the repo root (gitignored) or pass them under `"env"` in the entry
above. Never use the publication's own accounts.

## Tools

| Prefix | Tools |
| --- | --- |
| status | `toolkit_status`, `reports_list`, `report_read` |
| archive_ | `add`, `capture`, `list`, `diff`, `wayback`, `import`, `run_due`, `report`, `browser` (`add` and `capture` take `browser=true` for a headless browser render) |
| bsky_ | `watchlist`, `add_term`, `add_account`, `pull`, `snapshot`, `thread`, `posts`, `digest` |
| telegram_ | `watchlist`, `add_channel`, `add_term`, `pull`, `search`, `post`, `posts`, `digest` (public channel previews, no account) |
| runner_ | `steps`, `run`, `set`, `gate`, `history`, `launchd` (the schedule and the opsec gate) |
| brief | `brief` (one page across every tool for a window; `write=true` saves it), `brief_history` |
| domain_, opsec_ | `domain_add`, `domain_add_case`, `domain_list`, `domain_run`, `domain_show`, `domain_changes`, `domain_shared`, `domain_report`, `opsec_check`, `opsec_checklist` |
| watch_ | `sources`, `run`, `alert_rules`, `add_alert`, `alert_hits`, `items`, `pair_check`, `digest` |
| reddit_ | `status`, `search`, `thread`, `track`, `run`, `report`, `digest` (all accept `fixtures=true` for sample data) |
| trace_ | `cases`, `new`, `search`, `add_pickup`, `capture`, `ledger`, `timeline`, `report` |
| search, story_ | `search`, `search_index`, `story_new`, `story_link`, `story_auto_link`, `story_show`, `story_list`, `story_timeline`, `story_report` |
| cite_ | `cases`, `new`, `add_origin`, `add`, `discover`, `capture`, `analyse`, `show`, `graph`, `report` |
| evidence_ | `status`, `warc_sync`, `warc_verify`, `manifest`, `timestamp`, `verify`, `export` |

Every tool returns Markdown or plain text, never JSON. Report and digest tools also
write the file under `data/reports/<tool>/` so the same output is on disk.

Network tools respect the per-host rate limiter and can take from seconds (one
capture) to minutes (a full official-sources run or a propagation capture). The
Claude app waits; the command line and the web app are better for very long jobs.

## Run it by hand

```bash
uv run ttw-mcp            # speaks MCP on stdin/stdout; for clients, not people
```

## Tests

```bash
uv run pytest tools/mcp
```

Offline: tool registration, the database-only tools, the archive import path, and the
Reddit fixture flow against a temporary data directory.
