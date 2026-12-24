# VOZ Knowledge MCP

Local MCP server for searching, archiving, and summarizing [VOZ](https://voz.vn/) forum threads. Ask a question and it searches VOZ live; no thread URL is needed. It stores thread content locally, cleans forum noise, preserves useful links, and builds full-thread packets for AI agents to synthesize practical knowledge notes.

Target forum: [https://voz.vn/](https://voz.vn/)

This is a fork of [hbui290/voz-knowledge-mcp](https://github.com/hbui290/voz-knowledge-mcp) that adds live search, active threads, chunked reading of long threads, and Windows support.

## Features

- Search VOZ live by keyword, read the most relevant threads, and return dated, linked posts for an AI agent to answer from.
- List the threads being discussed most right now, by box or topic.
- Crawl public VOZ threads and save posts/assets to SQLite.
- Open protected pages in a dedicated [CloakBrowser](https://github.com/CloakHQ/CloakBrowser) window that passes Cloudflare's check by itself, with web search as the fallback.
- Search archived posts quickly, or group search results by topic.
- Build full-thread packets for long-form insight writing instead of relying on small search samples.
- Extract useful links while removing VOZ mechanics such as `goto/post?id=...`.
- Keep human-readable reports and machine-readable crawl data in local ignored folders.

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

Download the browser (about 200 MB, once). Otherwise the first search downloads it and may time out in your MCP client:

```bash
python -m voz_knowledge_mcp.cli install
```

Search VOZ live:

```bash
python -m voz_knowledge_mcp.cli ask "laptop pin"
python -m voz_knowledge_mcp.cli hot
```

Run a quick public crawl:

```bash
python -m voz_knowledge_mcp.cli summarize-thread "https://voz.vn/t/example.123/" --mode public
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
tool_timeout_sec = 300  # login_voz waits up to 150 seconds for you, after passing any VOZ check.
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
| `ask_voz(query, urls=None, box=None, max_threads=3)` | Answer a question: search VOZ live and read the best threads. `urls` skips the search. |
| `search_voz(query, box=None, sort="relevance", newer_than_days=None, title_only=False, limit=10)` | List matching threads with links and excerpts. |
| `hot_threads(box=None, topic=None, limit=10)` | List the threads being discussed most right now. |
| `read_voz_pages(url, start_page=1)` | Read a whole thread in chunks for in-depth research. |
| `save_voz_report(title, markdown)` | Save a finished report under `reports/voz/`. |
| `read_thread(url, mode="auto", max_pages=None)` | Archive a VOZ thread and return where it was saved. |
| `summarize_thread(url, mode="auto")` | Create a readable Markdown summary under `reports/voz/summaries/`. |
| `search_archive(query, limit=50)` | Do a quick keyword lookup in archived posts. |
| `search_archive_grouped(query, limit_per_group=5, max_matches=500)` | Search and group matching posts by topic. |
| `extract_links(url, mode="auto")` | Extract external links, images, and attachments from a thread. |
| `crawl_threads(urls, mode="auto", max_pages=None)` | Archive several threads. |
| `build_thread_packet(url, mode="auto", max_posts=None)` | Build a clean full-thread packet for insight synthesis. |
| `topic_digest(url, topic, mode="auto", max_posts=200)` | Digest one topic from the full thread. |
| `read_skill(name)` | Get a skill's instructions in a client that cannot load skills over MCP. |
| `login_voz()` | Log in to VOZ in the server's browser window, or retry at once after a check nobody passed. |

## CLI Examples

```bash
python -m voz_knowledge_mcp.cli read-thread "https://voz.vn/t/example.123/" --mode public --max-pages 2
python -m voz_knowledge_mcp.cli summarize-thread "https://voz.vn/t/example.123/" --mode auto
python -m voz_knowledge_mcp.cli search-archive "keyword"
python -m voz_knowledge_mcp.cli search-archive-grouped "affiliate"
python -m voz_knowledge_mcp.cli build-thread-packet "https://voz.vn/t/example.123/"
python -m voz_knowledge_mcp.cli topic-digest "https://voz.vn/t/example.123/" "facebook reels"
python -m voz_knowledge_mcp.cli login
python -m voz_knowledge_mcp.cli doctor
```

## Live Search

VOZ protects its search page with a Cloudflare check, so keyword search runs in CloakBrowser, a Chromium build that websites see as a normal browser. It has its own profile under `archive/browser-profiles/cloakbrowser/` and never uses your everyday browser or its profile. A search goes through these steps and stops at the first that works:

1. The check passes by itself, usually within 4 to 7 seconds. VOZ search works without a login.
2. After 10 seconds, the server moves the mouse to the checkbox and clicks it, at most twice. Set `VOZ_CAPTCHA_SOLVER=off` to skip this step.
3. The window appears and you have 60 seconds (`VOZ_VERIFY_WAIT_SECONDS`) to pass the check, or to log in if VOZ asks for it.
4. The tool returns `needs_web_search: true` with a query. The AI client uses its own web search and passes the links back through `ask_voz(urls=[...])`. Results found that way may miss the newest posts.

After step 4 the server does not open VOZ in the browser for 3 minutes (`VOZ_COOLDOWN_SECONDS`, 0 turns the pause off), because retrying at once tends to prolong Cloudflare's block. Searches go straight to web search meanwhile. `login_voz` retries at once and ends the pause when VOZ opens again, even if you do not log in.

On Windows the window stays hidden, with no taskbar button, except in step 3 and during `login_voz`. If you have not logged in after 150 seconds, `login_voz` leaves the window open for you to finish, and you close it yourself. The hidden browser closes after 10 minutes without use (`VOZ_BROWSER_IDLE_SECONDS`), and its saved login stays in the profile. Set `VOZ_SHOW_BROWSER=1` to always keep the window visible, for example while debugging. On macOS and Linux the window is always visible, and you close it yourself. Linux needs a display, for example through `xvfb-run`.

Only automate VOZ access that you are permitted to automate.

- `ask_voz` reads each thread's first page, the page of the best match, and the two newest pages. Without a `box`, it reads buy/sell boxes last.
- VOZ search requires every keyword to match, so 2-4 keywords work best.
- `hot_threads` ranks by replies and views per hour of age, and favors threads with recent posts. It reads public pages and needs no browser.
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

This runs the server over HTTP so that claude.ai and the Gemini web app can reach it as a custom connector. It works while your computer is on.

1. Choose a password of at least 12 characters. Only its scrypt hash is stored, in `~/.voz-mcp` (change with `VOZ_DATA_DIR`).

   ```powershell
   .venv\Scripts\python -m voz_knowledge_mcp.remote --set-password
   ```

2. Give the server an HTTPS address with a tunnel, for example a Cloudflare Tunnel public hostname that points to `http://127.0.0.1:8788`. Never open the port itself to the Internet.
3. Start it in the background, now and at every sign-in to Windows:

   ```powershell
   scripts\install-connector.ps1 -PublicUrl https://voz.example.com
   ```

   The archive and reports are kept in this project's folder. To move the connector to another copy of the project, copy `archive/` and `reports/` there first.

   On other systems, run `python -m voz_knowledge_mcp.remote --public-url https://voz.example.com` with your service manager.

4. In Claude, open Settings, Connectors, Add custom connector, enter `https://voz.example.com/mcp`, and sign in with the password. In Gemini, add a custom connected app with the same address and leave Client ID and Client secret empty.

Anyone with the password can use every tool, including reading your archive and saving reports on this computer. Sign-ins are delivered only to the addresses of Claude and of Gemini's custom apps, five wrong passwords lock the sender out for 15 minutes, and tokens are stored as hashes. Setting a new password, or deleting `oauth-state.json`, signs every client out. Errors are in `server.log`.

Cloudflare checks and `login_voz` open their window on the computer that runs the server. From a phone, pass them there or let the search fall back to web search.

## Read Modes

`mode="auto"` reads public content, and opens the browser only when VOZ refuses it or shows no posts.

`mode="public"` reads only content visible without login.

`mode="browser"` reads through the dedicated CloakBrowser window, with your VOZ login if you have used `login_voz`.

## Browser

The browser is [CloakBrowser](https://github.com/CloakHQ/CloakBrowser) 0.6, following the approach of [shopee-mcp](https://github.com/bintangtimurlangit/shopee-mcp). Version 0.7 and later need a license key on every launch; 0.6 does not. A key in `CLOAKBROWSER_LICENSE_KEY` is optional and makes 0.6 download the newer Pro build. Playwright stays below 1.65, which CloakBrowser 0.6 cannot use.

- **One browser, shared.** All servers and commands that use the same archive folder share one running browser, so Claude Desktop and Claude Code can search at the same time.
- **Same identity every time.** The profile keeps one fingerprint, with a Vietnamese locale and timezone to match VOZ. To get a new one, close the browser and delete `.cloakbrowser-seed` in the profile.
- **Login.** Ask your agent to call `login_voz`, or run `python -m voz_knowledge_mcp.cli login`. Log in once in the window that opens. The server never sees your password.
- **Problems.** `python -m voz_knowledge_mcp.cli doctor` shows whether the browser is downloaded and running.

The server controls the browser through CDP (Chrome DevTools Protocol) on a random port of `127.0.0.1`. Never expose that port to a network, because anything that reaches it controls the browser session.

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
- `archive/browser-profiles/`: the dedicated browser profile, including your VOZ login.

Both `reports/` and `archive/` are ignored by git because they may contain crawled forum content, private session data, or user-specific notes.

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

- This project does not bypass VOZ permissions or login requirements. It only clicks the checkbox of a Cloudflare check in its own browser window; it does not log in or grant access to restricted content.
- It does not store VOZ passwords.
- It does not use cookies by default.
- It does not OCR or interpret screenshots in v1.
- Search is keyword/heuristic based; semantic embedding search is not included in v1.
- MCP prepares clean source material. The final insight writing should still be done by an AI agent or human reviewer.

## Privacy and Safety

Keep this server local, or behind the sign-in of the [remote connector](#remote-connector). Do not expose browser CDP ports publicly. Do not commit `archive/`, `reports/`, browser profiles, cookies, exported private content, or other session data.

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

- **Types** (`voz_knowledge_mcp/models.py`): allowed values, archive rows, posts and crawl results. MCP tool schemas and CLI choices are built from the same types.
- **Lint** (`pyproject.toml`): code patterns that have already caused a bug here. Add a new one under `banned-api`, with a message saying what to use instead.
- **Tests** (`tests/`): behaviour, including the top-level fields of the other tool results. Shared set-up is in `tests/support.py`.

## License

MIT
