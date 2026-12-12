# mcp-stdio-dupes

Finds the processes of stdio MCP servers running on your local machine and groups them by command line. It reports duplicate copies, orphans whose client is gone, and the RAM they waste. It never kills anything: for orphans it shows the command to run yourself, for duplicates it tells you which client to restart.

Every MCP client (Claude Code, Codex, Cursor, …) starts its own copy of each stdio server, and copies often survive after the client crashes. This server helps you see them.

Everything runs on your machine. Command lines are redacted before they are returned (see [Redaction](#redaction)).

## Tools

| Tool | What it does |
| --- | --- |
| `elenca_server(min_mb=0)` | Lists processes that look like stdio MCP servers: PID, process name, start time, redacted command, parent PID and name, memory in MB. Only shows processes using at least `min_mb` MB. |
| `trova_duplicati(min_copie=2)` | Copies of the same server under the same live client. For each group: the copies (`pid`, `avvio` start time, `mb`), the total MB, `mb_in_piu` (all copies but the largest one) and a `consiglio`. No kill command, see below. |
| `trova_orfani()` | Finds stdio MCP servers left without a client. For each entry: process name, start time, MB used, `da_verificare`, and, for true orphans only, a `comando_proposto` plus the name and start time of every PID it lists (`processi`). |
| `confronta_config(client="claude")` | Reads the MCP config of a client (`claude` or `codex`) and counts the live copies of each configured stdio server, per client, plus orphaned copies. `duplicato` means the same as in `trova_duplicati`. Returns a clear error if no config file is found or it is malformed. |

### Duplicates: restart the client

A duplicate group is: same command line, same live client, same working directory (`cwd`) and same environment fingerprint (a SHA-256 hash of the process environment; the environment itself is never returned). This matters because two copies of the same command can both be in use: two config entries such as `github-work` and `github-personal` can run the same `npx` command with different tokens in `env`, or a relative script can run from different directories. Those are not duplicates.

If the working directory or the environment of a copy cannot be read (permissions), the group is marked `"da_verificare": true`: check it yourself before acting.

Even when one copy really is extra, there is no way to know from outside which copy the client is talking to. So `trova_duplicati` never picks a copy to keep and never proposes a kill command. Each group carries the advice `restart the client (<client name>) to drop the extra copies`: the client then starts exactly the copies it needs.

### Orphans: `comando_proposto`

Walking up the parent chain (intermediate processes such as `cmd /c`, `sh -c`, `npx`, `uvx`, `node npx-cli.js` are skipped), `trova_orfani` tells two cases apart:

- **True orphan** (`"da_verificare": false`): the parent no longer exists, or, on Windows, its PID was recycled by a newer process. The client is gone, so a `comando_proposto` is given.
- **Possible service** (`"da_verificare": true`, `"motivo": "may be a service started on purpose"`): the parent is `init`, `launchd` or `systemd` (PID 1). That is what a stale process looks like on macOS and Linux, but it is also what a server started on purpose looks like (a LaunchAgent, a `systemd --user` unit, an MCP gateway). No `comando_proposto` is given: check it yourself.

The `comando_proposto` lists the server and all its descendants explicitly. The descendants come from the same snapshot, with the same recycled-PID check:

- Windows: `taskkill /F /PID <pid> /PID <child1> /PID <child2> …`. `/T` is never used: taskkill follows parent PIDs even after they have been reassigned, so it could close unrelated processes. `/F` is needed because processes without a window do not close otherwise;
- macOS and Linux: `kill <pid> <child1> <child2> …`.

PIDs get recycled. Before running a `comando_proposto`, check that EVERY PID it lists, the children included, still has the process name and start time reported in `processi` (Task Manager / `tasklist /FI "PID eq <pid>"` on Windows, `ps -o pid,lstart,comm -p <pid>` on macOS and Linux). This server never kills anything; it shows the command to run yourself.

### Detection

A process counts as an MCP server in three ways:

1. **Name with `mcp`**: the server name (see below) contains `mcp`;
2. **Entry in a config that is read**: its command line matches a stdio server entry of a client config that `confronta_config` reads (Claude Code, its project `.mcp.json` files, Claude Desktop, Codex; see [Environment variables](#environment-variables)), with the same matching as `confronta_config`. This is how servers without `mcp` in their name, such as `uvx video-spec-check`, are found. Entries without a file or package (for example a bare `python`) are ignored, so they do not turn every `python` process into a server;
3. **`MCP_STDIO_DUPES_EXTRA`**: the server name contains one of the extra keywords in that variable.

For the first and third way, a process counts only by its executable name or by the first file/package argument after an interpreter or launcher (`node`, `python`, `uv`, `uvx`, `npx`, `npm exec`, `pnpm dlx`, `bun`, `bunx`, `deno`, `cmd /c`, `docker run`). Values of launcher options are skipped (`uv --directory/--from/--with/--python/--project/-p`, `node -r/--require/--import/--loader`, `python -X/-W`, `deno --config/-c`, and the `docker run` options that take a value, such as `-e`, `-v`, `--name`, `--network`, `--platform`, `--pull`, `-m/--memory`, `--cpus`, `-l/--label`, `-u/--user`, `-w/--workdir`, `--entrypoint`, `--env-file`, `--mount`, `-h/--hostname`, `--restart`, `--runtime`, `--gpus`, `--ulimit`, `--cap-add`, `--cap-drop`, `--device`, `--security-opt`, `--log-driver`, `--log-opt`); with `node -e` or `python -c` there is no file, so it is not a server.

Only the name counts, never the folders on the path: the file name without extension, or, inside `node_modules`, the package (`@scope/name` or `name`). So `C:\dev\mcp-app\.venv\Scripts\pytest.exe` is not a server, while `node .../node_modules/@modelcontextprotocol/server-memory/dist/index.js` is. That name must contain `mcp` as a separate word (split by `-`, `_`, `/`, `.`, `@`) or at the start or end, e.g. `@modelcontextprotocol/server-filesystem`, `mcp-server-git`, `server-mcp`. Data files (`.json`, `.txt`, `.md`, `.toml`, `.yaml`, `.yml`, `.log`) never count, and known clients are excluded.

A server and its children (for example `cmd /c npx …` → `node npx-cli.js …` → `node …/server-x/index.js`) are counted once: only the topmost server of a chain is a root, even when non-MCP processes sit in between.

### Memory

Memory includes all child processes of each server. For each process it uses USS when the system allows it, otherwise RSS. Results say which one was used: `uss` only if every counted process was measured with USS, `rss, approximate…` if some were measured with RSS (which also counts shared memory), `partial…` if some processes could not be measured at all; `non_misurati` gives how many.

The RAM of a Docker container is not counted: for `docker run …` only the `docker` client process is measured, not the container, which runs under the Docker daemon (or its VM).

If the process list cannot be read to the end, the tools return the processes read up to that point and an `avvisi` entry saying so.

### Redaction

Before any command line is returned, these are replaced by `***`:

- the value after an option that contains a whole secret word (`key`, `token`, `secret`, `password`, `passwd`, `pwd`, `credential`, `auth`), e.g. `--api-key X`, `--apiKey X`; flags like `--author`, `--no-auth` or `--verbose` never hide the next argument, and neither does an option followed by another option or by the server package name; after `--password`, `--secret`, `--pwd` (and similar) the next argument is always hidden, even if it starts with `-`; `--name=value` is hidden when the name contains one of those words;
- credentials in URLs, up to the last `@` before `?`, `#` or a space, so passwords containing `@` or `/` are fully hidden (`scheme://user:p@ss@host` becomes `scheme://***@host`), and URL query parameters whose name contains `key`, `token`, `secret`, `password`, `auth`, `apikey`, `api_key`, `access`, `code`, `sig` or `signature`;
- the value of any `Name: value` pair whose name contains a secret word (`Authorization:`, `X-Custom-Token:`, `CONTEXT7_API_KEY:`, `x-api-key:` …) and values after `Bearer ` / `Basic `, also inside `--header "..."` and `-H "..."`;
- JSON keys with a secret name inside an argument (`{"apiKey":"***"}`), connection-string pairs (`Server=db;Password=***;`) and `NAME=value` assignments anywhere in an argument or a `sh -c "..."` line;
- UUIDs after a secret name, and values that look like keys (`sk-…`, `ghp_…`, `github_pat_…`, `glpat-…`, `xox…-`, `AKIA…`, `AIza…`, long hex or base64 strings).

## Environment variables

All optional.

| Variable | Meaning | Default |
| --- | --- | --- |
| `MCP_STDIO_DUPES_CLAUDE_CONFIG` | Path of the Claude Code config read by `confronta_config("claude")` | `$CLAUDE_CONFIG_DIR/.claude.json`, else `~/.claude.json` |
| `CLAUDE_CONFIG_DIR` | Claude Code config directory (standard Claude Code variable) | home directory |
| `MCP_STDIO_DUPES_CLAUDE_DESKTOP_CONFIG` | Path of the Claude Desktop config | Windows: `%APPDATA%\Claude\claude_desktop_config.json` and the Microsoft Store (MSIX) install `%LOCALAPPDATA%\Packages\Claude_*\LocalCache\Roaming\Claude\claude_desktop_config.json`; macOS: `~/Library/Application Support/Claude/claude_desktop_config.json`; Linux: `~/.config/Claude/claude_desktop_config.json` |
| `MCP_STDIO_DUPES_CODEX_CONFIG` | Path of the Codex config read by `confronta_config("codex")` | `$CODEX_HOME/config.toml`, else `~/.codex/config.toml` |
| `CODEX_HOME` | Codex home directory (standard Codex variable) | `~/.codex` |
| `MCP_STDIO_DUPES_EXTRA` | Extra comma-separated keywords that mark a server name as an MCP server (e.g. `context7,playwright`); matched against the name only, never the folders | empty |

The config files above are also read by `elenca_server`, `trova_duplicati` and `trova_orfani` to recognize servers whose name has no `mcp` (see [Detection](#detection)); a missing or malformed file is simply skipped there.

For `claude`, `confronta_config` reads the user and project servers in `.claude.json`, the `.mcp.json` file of each project listed there, and the Claude Desktop config; each server says which file it comes from. Files with a UTF-8 BOM are accepted; files that cannot be accessed (permissions) count as missing.

To match a config entry with a running process, `confronta_config` compares the command and the arguments in order. Arguments that are paths are compared as whole paths, with uniform separators and, on Windows, case-insensitively (`node C:/a/mcp-a/dist/index.js` and `node C:/b/mcp-b/dist/index.js` are different servers). Text after `cmd /c` (or `cmd /d /s /c "…"`) is split into words first, so `cmd.exe /d /s /c "npx -y @x/y"` matches the entry `npx -y @x/y`; the `^` escapes that cmd adds are removed (`npx ^-y^ ^@x/y^`).

Entries started with `npx` or `uvx` are matched by launcher, package and server arguments; the launcher's own options (`-y`, `--from …`) do not matter:

- `npx` also covers `npm exec`, `npm x`, `node …/npx-cli.js`, `node …/npm-cli.js exec` and the package's own `node` process inside the npx cache (`…/_npx/<hash>/node_modules/<package>/…`);
- `uvx` also covers `uv tool run` and `uv tool uvx`;
- the package is compared without its version suffix but with its scope: `@scope/name@latest`, `@scope/name@1.2.3` and `@scope/name` are the same, `@other/name` is not; `uvx --from pkg==0.1.0 pkg` matches the entry `uvx pkg`.

The whole chain (`cmd /c` → `npx` → `node` of the package) counts as one copy.

All tools are read-only and are annotated with `readOnlyHint: true`.

## Installation

Requires [uv](https://docs.astral.sh/uv/). In Claude Code:

```bash
claude mcp add mcp-stdio-dupes -- uvx mcp-stdio-dupes
```

In Claude Desktop or Cursor, in the MCP servers configuration:

```json
{ "mcpServers": { "mcp-stdio-dupes": { "command": "uvx", "args": ["mcp-stdio-dupes"] } } }
```

Note: on some systems, reading the command line, working directory, environment or memory of processes owned by other users requires elevated privileges; those processes are skipped, marked `da_verificare`, or reported as not measured.

## License

MIT

<!-- mcp-name: io.github.cedrinoalessio-jpg/mcp-stdio-dupes -->
