# elation-patient-mcp

> [!NOTE]
> This implementation is not tested against production services yet. It was written against
> documentation and I'm awaiting a client ID before I can use this myself.

Read-only MCP server for your own patient record at an Elation Health practice. It signs in
as you, the patient, through Elation's certified FHIR API (SMART on FHIR standalone patient
launch with PKCE), so an agent can answer questions about your own problems, medications,
allergies, results, visits and notes. It never writes to the record.

## Before you start: a client id from Elation

Elation has no self-service sign-up for apps. To use this against your real record you need a
client id for a **public** (no secret) SMART app with the redirect URI
`http://127.0.0.1:8765/callback`, requested from Elation Health. See
[docs/DESIGN.md](docs/DESIGN.md#registration) for what to ask for and why they have to answer.

## Quickstart

```bash
git clone https://github.com/dcode/elation-patient-mcp.git
cd elation-patient-mcp && uv sync
```

Sign in once in your browser. You log in on Elation's own page and pick your record; this tool
only receives a one-time code and never sees your password:

```bash
export ELATION_CLIENT_ID=<your-client-id>
uv run elation-patient-mcp login
uv run elation-patient-mcp status
```

The sign-in is kept in `~/.config/elation-patient-mcp/tokens.json` (mode 0600) and refreshed
automatically; it lasts until the refresh token expires (Elation's default is 90 days of
inactivity). `elation-patient-mcp logout` deletes it.

Register the server with an agent host that reads the common `mcpServers` JSON shape:

```json
{
  "mcpServers": {
    "elation-patient": {
      "command": "uv",
      "args": ["run", "--directory", "/path/to/elation-patient-mcp", "elation-patient-mcp", "serve"],
      "env": { "ELATION_CLIENT_ID": "<your-client-id>" }
    }
  }
}
```

| Setting | Environment variable | Default |
|---|---|---|
| `--client-id` | `ELATION_CLIENT_ID` | required |
| `--fhir-base-url` | `ELATION_FHIR_BASE_URL` | `https://fhir.elationemr.com/fhir` |
| `--token-file` | `ELATION_TOKEN_FILE` | `~/.config/elation-patient-mcp/tokens.json` |
| `--port` (login) | `ELATION_REDIRECT_PORT` | `8765` |

### Tools

| Tool | What it returns |
|---|---|
| `connection_status` | Which FHIR server and patient the sign-in is for |
| `my_profile` | Name, date of birth, gender |
| `list_records` | Short summaries, newest first, of one kind: conditions, medications, allergies, immunizations, procedures, visits, reports, documents, care plans, care team, goals, orders, devices |
| `list_observations` | Vitals, labs and other measurements with their values, by category, LOINC code and date |
| `get_record` | One resource in full, as FHIR JSON |
| `read_document` | A clinical note's text (plain text or HTML); other formats are described, not decoded |

Everything the tools return is your health information. Use an agent host you trust with it.

## Design and roadmap

[docs/DESIGN.md](docs/DESIGN.md) records the design: the problem, the decisions made and the
reasons for them. [docs/ROADMAP.md](docs/ROADMAP.md) tracks what is done, what still needs
checking, and what comes next.

## Development

Install the git hooks once after cloning:

```bash
uv run pre-commit install
```

The hooks lint and format Python (ruff), Markdown (rumdl) and TOML (taplo), and type-check
with ty. To run everything by hand:

```bash
uv run pre-commit run --all-files
```

```bash
uv run pytest
```

### Continuous integration

GitHub Actions runs on every pull request and on every push to `main`:

| Job | What it does |
|---|---|
| Lint, format and type-check | All pre-commit hooks: ruff, rumdl, taplo and ty |
| Test | The test suite with the coverage threshold, on Linux and macOS |
| Build | Builds the sdist and wheel, installs the wheel into a clean environment, and uploads both as an artifact |

Dependabot opens weekly pull requests for GitHub Actions and Python dependency updates.

### Releasing

1. Bump the version: `hatch version minor` (or `patch`, `major`), then commit.

2. Tag that commit with the same version, prefixed with `v`, and push the tag:

   ```bash
   git tag v0.2.0 && git push origin v0.2.0
   ```

The release workflow checks that the tag matches `__version__`, runs the full CI suite, and
publishes a GitHub release with the sdist and wheel attached and generated release notes. It
does not publish to PyPI.

### With hatch

The same checks are available as [hatch](https://hatch.pypa.io/) commands, which manage their
own environments:

| Command | What it runs |
|---|---|
| `hatch test` | The test suite with branch coverage and the 100% threshold |
| `hatch test -k name --no-cov` | A subset of tests, without the coverage threshold |
| `hatch fmt` | ruff lint (with fixes) and format, using this project's settings |
| `hatch fmt --check` | The same, reporting only |
| `hatch run types` | ty type check |
| `hatch run hooks` | Every pre-commit hook on all files |
| `hatch run check` | Hooks, then tests |
| `hatch build` | Build the sdist and wheel into `dist/` |

Tool settings live in `pyproject.toml`, except taplo's, which it only reads from
`.taplo.toml`.
