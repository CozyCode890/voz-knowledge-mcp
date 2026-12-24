# VOZ Knowledge MCP

Local MCP server for searching, archiving, and summarizing [VOZ](https://voz.vn/) forum threads. Ask a question without a thread URL: this server finds the threads in a local index of every public thread title, and reads them. It stores thread content locally, cleans forum noise, preserves useful links, and builds full-thread packets for AI agents to synthesize practical knowledge notes.

Target forum: [https://voz.vn/](https://voz.vn/)

This is a fork of [hbui290/voz-knowledge-mcp](https://github.com/hbui290/voz-knowledge-mcp) that adds thread search, active threads, chunked reading of long threads, and Windows support.

## Features

- Find threads by title among all public VOZ threads, without a browser, and return dated, linked posts to answer from.
- List the threads being discussed most right now, by box or topic.
- Crawl public VOZ threads and save posts/assets to SQLite.
- Search archived posts quickly, or group search results by topic.
- Build full-thread packets for long-form insight writing instead of relying on small search samples.
- Extract useful links while removing VOZ mechanics such as `goto/post?id=...`.
- Keep human-readable reports and machine-readable crawl data in local ignored folders.

Tools that take a thread link also take any VOZ post link (`/t/...post-N`, `/p/N`, `/posts/N`, `/goto/post?id=N`) and find its thread.

## Quick Start

Requires Python 3.10+.

```bash
python3 -m venv .venv
. .venv/bin/activate
python -m pip install -r requirements.txt
```

On Windows (PowerShell):

```powershell
python -m venv .venv
.venv\Scripts\python -m pip install -r requirements.txt
```

Build the title index once, find threads, and read the ones you picked:

```bash
python -m voz_knowledge_mcp.cli hot
python -m voz_knowledge_mcp.cli update-index
python -m voz_knowledge_mcp.cli search "laptop chai pin" --variant "thay pin laptop"
python -m voz_knowledge_mcp.cli ask "https://voz.vn/t/example.123/post-456"
```

Run a quick public crawl:

```bash
python -m voz_knowledge_mcp.cli summarize-thread "https://voz.vn/t/example.123/"
```

Human-readable VOZ Markdown output is written under `reports/voz/`. Crawl data, raw HTML, JSON exports, and packets are written under `archive/`.

Run as an MCP server:

```bash
python -m voz_knowledge_mcp.server
```

## MCP Client Config

Example MCP config:

```toml
[mcp_servers.voz_knowledge]
command = "/path/to/voz-knowledge-mcp/.venv/bin/python"
args = ["-m", "voz_knowledge_mcp.server"]
cwd = "/path/to/voz-knowledge-mcp"
tool_timeout_sec = 180  # Archiving a long thread reads its pages one by one.
```

Use the Python executable from your virtual environment when possible. If your MCP client launches commands through a shell, the same command is:

```bash
cd /path/to/voz-knowledge-mcp
.venv/bin/python -m voz_knowledge_mcp.server
```

Some clients, such as Claude Code, have no `cwd` setting. Pass absolute paths instead:

```json
{
  "mcpServers": {
    "voz_knowledge": {
      "command": "C:/path/to/voz-knowledge-mcp/.venv/Scripts/python.exe",
      "args": ["-m", "voz_knowledge_mcp.server"],
      "env": {
        "PYTHONPATH": "C:/path/to/voz-knowledge-mcp",
        "VOZ_ARCHIVE_DIR": "C:/path/to/voz-knowledge-mcp/archive",
        "VOZ_REPORTS_DIR": "C:/path/to/voz-knowledge-mcp/reports/voz"
      }
    }
  }
}
```

## Skills

The server delivers four skills over MCP, through the [Skills extension](https://modelcontextprotocol.io/extensions/skills/overview). They are written in Vietnamese.

| Skill | Use when |
| --- | --- |
| `tu-van-mua` | Deciding whether to buy something: praise, complaints, common faults, asking prices on VOZ, and a verdict. |
| `nghien-cuu-sau` | Researching a topic across many threads, read to the end. Saves a report. |
| `diem-tin` | Catching up on active threads about AI, programming, technology and education, or a topic you name. |
| `rut-kinh-nghiem` | Turning one long thread into a practical guide. Saves a report. |

- **Claude Code**, in a terminal or the desktop app's Code tab: type `/voz_knowledge:tu-van-mua`, or just ask. It needs version 2.1.331 or later, and the server must be added to Claude Code itself, because Claude Code does not load skills from servers in `claude_desktop_config.json`:

  ```bash
  claude mcp add voz_knowledge --scope user -e PYTHONPATH=/path/to/voz-knowledge-mcp -e VOZ_ARCHIVE_DIR=/path/to/voz-knowledge-mcp/archive -e VOZ_REPORTS_DIR=/path/to/voz-knowledge-mcp/reports/voz -- /path/to/voz-knowledge-mcp/.venv/bin/python -m voz_knowledge_mcp.server
  ```

- **Claude chat**, in the desktop app, on the web and on phones: skills appear only when the server is a claude.ai connector. See [Remote connector](#remote-connector).
- **Clients without skill support**: the AI client reads the same instructions with the `read_skill` tool.
- **Agents that load skills from folders**, such as Codex: copy the folders in `skills/`.

Each skill is one `skills/<name>/SKILL.md`. Restart the server after editing one.

## Tools

| Tool | Use when |
| --- | --- |
| `ask_voz(query, urls=None, box=None, max_threads=3)` | Answer a question from the threads in `urls`. Without `urls` it returns the same result as `search_voz`. |
| `search_voz(query, box=None, sort="relevance", newer_than_days=None, title_only=False, variants=None)` | Find threads whose title, or a post read before, matches the keywords or any of the variants. Also get the ways to search inside all posts. |
| `hot_threads(box=None, topic=None, limit=10)` | List the threads being discussed most right now. |
| `read_voz_pages(url, start_page=1)` | Read a whole thread in chunks for in-depth research. |
| `save_voz_report(title, markdown)` | Save a finished report under `reports/voz/`. |
| `read_thread(url, max_pages=None)` | Archive a VOZ thread and return structured posts/assets. |
| `summarize_thread(url)` | Create a readable Markdown summary under `reports/voz/summaries/`. |
| `search_archive(query, limit=50)` | Do a quick keyword lookup in archived posts. Every word must match, in the post, its thread's title or its author. |
| `search_archive_grouped(query, limit_per_group=5, max_matches=500)` | Search and group matching posts by topic. |
| `extract_links(url)` | Extract external links, images, and attachments from a thread. |
| `crawl_threads(urls, max_pages=None)` | Archive several threads. |
| `build_thread_packet(url, max_posts=None)` | Build a clean full-thread packet for insight synthesis. |
| `topic_digest(url, topic, max_posts=200)` | Digest one topic from the full thread. |
| `read_skill(name)` | Get a skill's instructions in a client that cannot load skills over MCP. |

## CLI Examples

```bash
python -m voz_knowledge_mcp.cli read-thread "https://voz.vn/t/example.123/" --max-pages 2
python -m voz_knowledge_mcp.cli summarize-thread "https://voz.vn/t/example.123/"
python -m voz_knowledge_mcp.cli search-archive "keyword"
python -m voz_knowledge_mcp.cli search-archive-grouped "affiliate"
python -m voz_knowledge_mcp.cli build-thread-packet "https://voz.vn/t/example.123/"
python -m voz_knowledge_mcp.cli topic-digest "https://voz.vn/t/example.123/" "facebook reels"
```

## Search

VOZ protects its search page with a Cloudflare check that refuses anything but a real browser. It also publishes a sitemap of its public threads, about 830,000, for search engines, and its `robots.txt` allows building a search index. So `search_voz` searches a local index of thread titles made from that sitemap:

- The server builds it in the background at the first search. That takes about 3 minutes and downloads about 31 MB. Until then, only the other ways below work. From the command line, build and update it with `update-index`.
- Later searches update it in the background: new threads at most every 30 minutes, the sitemap when VOZ publishes a new one, about once a day.
- Every word must match, in any order, and accents do not matter. `variants` adds other wordings, and a thread that matches any of them is found.
- With `box`, VOZ is asked for the box of up to 12 matching threads whose box is not known yet.
- The index is `voz_titles.sqlite`, next to the archive. You can delete it: the next search builds it again.

The index knows titles, not posts. For something said deep inside a thread, there are three more ways, in this order:

1. `search_voz` itself also searches the text of the archive, which holds the threads read before. It returns the best post of up to 10 threads in `archived_posts`, with the same word rules.
2. The AI client uses its own web search, limited to voz.vn. It covers all of VOZ, but misses threads, the newest ones above all.
3. When that finds fewer than 3 fitting threads, or the newest posts matter, Claude uses [Claude in Chrome](https://claude.com/chrome). If it is connected, Claude opens VOZ's own search in a new tab of your Chrome, collects the links, and closes the tab. The Claude app's built-in browser does not work here: the Cloudflare check blocks it. Without Chrome, the answer says that posts may be missing.

In each case, the client passes the links to `ask_voz(urls=[...])`, which reads the threads directly.

- `ask_voz` reads each thread's first page, the page each link points to (`/post-N` or `/page-N`), and the two newest pages.
- 2-4 keywords per wording work best.
- `hot_threads` ranks by replies and views per hour of age, and favors threads with recent posts.
- Threads that are read are archived, but every call fetches them again from VOZ.

VOZ's `robots.txt` reserves its content against AI training and asks that it be used by reference. Keep use personal, quote briefly, and link to the source posts.

## Knowledge Workflow

`search_archive` is for quick lookup only. Do not use a small search result set as the basis for full-thread insight writing.

For knowledge synthesis:

1. Archive the thread with `read_thread` or `summarize_thread`.
2. Build a full packet with `build_thread_packet`, or use `topic_digest` for one topic.
3. Remove low-signal posts such as bumps, bookmarks, thanks-only replies, app signatures, and empty replies.
4. Preserve meaningful resources: VOZ attachments, VOZ thread/post links, YouTube, Reddit, Facebook, TikTok, X/Twitter, Telegram, tool pages, files, and other external references.
5. Remove forum mechanics such as `voz.vn/goto/post?id=...`, profile/share/quote links, smilies, emoji CDN, and `data:image` placeholders.
6. Inspect preserved content links before writing a guide.
7. Treat screenshots as evidence tied to their source posts, not as standalone claims.

The `rut-kinh-nghiem` skill walks an AI client through this for one thread, and `nghien-cuu-sau` for a whole topic.

## Remote Connector

This runs the server over HTTP so that claude.ai can reach it as a custom connector. It works while your computer is on.

1. Choose a password of at least 12 characters. Only its scrypt hash is stored, in `~/.voz-mcp` (change with `VOZ_DATA_DIR`).

   ```powershell
   .venv\Scripts\python -m voz_knowledge_mcp.remote --set-password
   ```

2. Give the server an HTTPS address with a tunnel, for example a Cloudflare Tunnel public hostname that points to `http://127.0.0.1:8788`. Never open the port itself to the Internet.
3. Start it in the background, now and at every sign-in to Windows:

   ```powershell
   scripts\install-connector.ps1 -PublicUrl https://voz.example.com
   ```

   On other systems, run `python -m voz_knowledge_mcp.remote --public-url https://voz.example.com` with your service manager.

4. In Claude, open Settings, Connectors, Add custom connector, enter `https://voz.example.com/mcp`, and sign in with the password.

Anyone with the password can use every tool, including reading your archive and saving reports on this computer. Sign-ins are delivered only to Claude's own address, five wrong passwords lock the sender out for 15 minutes, and tokens are stored as hashes. Setting a new password, or deleting `oauth-state.json`, signs every client out. Errors are in `server.log`.

## Threads That Need a Login

This server reads only what VOZ shows without a login. For anything else, the error tells the AI client to read the thread through Claude in Chrome, which uses the VOZ login already in your browser. That content is used for the answer and is not archived. Without Claude in Chrome, the client says the thread could not be read.

## Local Data

Paths are relative to the project directory or MCP `cwd`, not to a fixed machine path.

Human-readable VOZ documents are written under `reports/voz/`:

- `reports/voz/summaries/`: Markdown summaries created by `summarize_thread`.
- `reports/voz/`: recommended place for final human-written VOZ insight notes or guides created from MCP output.

Machine-readable crawl data is written under `archive/`:

- `archive/voz_archive.sqlite`: SQLite archive.
- `archive/raw/`: raw HTML snapshots for debugging.
- `archive/exports/`: JSON exports.
- `archive/packets/`: full-thread knowledge packets.

Both `reports/` and `archive/` are ignored by git because they may contain crawled forum content, or user-specific notes.

You can override the defaults:

```bash
python -m voz_knowledge_mcp.cli --reports-dir reports/voz --archive-dir archive summarize-thread "https://voz.vn/t/example.123/"
```

For MCP server usage, set environment variables:

```bash
VOZ_REPORTS_DIR=reports/voz
VOZ_ARCHIVE_DIR=my-archive
VOZ_ARCHIVE_DB=my-archive/voz_archive.sqlite
```

## Limitations

- This project does not bypass VOZ permissions, login requirements or Cloudflare checks.
- It finds threads by title. Searching inside posts it has not archived depends on the AI client's web search or browser.
- It does not store or use VOZ passwords or cookies.
- It does not OCR or interpret screenshots in v1.
- Search is keyword/heuristic based; semantic embedding search is not included in v1.
- MCP prepares clean source material. The final insight writing should still be done by an AI agent or human reviewer.

## Privacy and Safety

Keep this server local, or behind the sign-in of the [remote connector](#remote-connector). Do not commit `archive/`, `reports/`, or exported content.

When summarizing forum content, preserve useful source links and avoid presenting unverified claims as facts.

## Check a change

```bash
python -m pip install -r requirements-dev.txt
python -m mypy
python -m ruff check .
python -X warn_default_encoding -W error::EncodingWarning -m unittest discover -s tests
```

The test options turn a file opened without `encoding=` into an error; Windows would otherwise use a legacy encoding.

A mistake should be caught by the earliest check that can see it:

- **Types** (`voz_knowledge_mcp/models.py`): allowed values, archive rows, posts and crawl results. MCP tool schemas and CLI choices are built from the same types. An unknown value is `None` or left out, never `0` or an empty result, so that "VOZ did not say" cannot pass for "there is none".
- **Lint** (`pyproject.toml`): code patterns that have already caused a bug here. Add a new one under `banned-api`, with a message saying what to use instead.
- **Tests** (`tests/`): behaviour, including the top-level fields of the other tool results. Shared set-up is in `tests/support.py`.

## License

MIT
