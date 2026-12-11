# elation-patient-mcp design

The design record: the problem, the decisions made and the reasons for them. What is done and
what comes next is tracked in [ROADMAP.md](ROADMAP.md).

## Problem Statement

A patient of a practice that runs Elation Health as its EMR can read their record in Elation's
patient portal (Patient Passport), but an AI agent cannot. Elation's own MCP server only
searches Elation's documentation, and Elation's practice-side API credentials are issued to
practice administrators, not patients. The patient wants their own agent to answer questions
from their own record, without depending on the practice to set anything up.

Constraints: the data is protected health information, so access must be the patient's own,
read-only, and kept on their machine. The Passport terms of service forbid robots, scrapers
and other automated access, so scraping the portal is not an option.

## Solution

Use the patient-access path that US certification rules require Elation to offer: its
ONC-certified (§170.315(g)(10)) FHIR R4 API with SMART on FHIR **standalone patient launch**.
The patient signs in on Elation's sign-in page and picks their own record; this tool is a
public OAuth client that proves itself with PKCE, receives the code on a loopback redirect,
and keeps the tokens in a private file. A local MCP server (stdio) then offers read-only
tools over the patient's own FHIR resources, summarized for an agent.

## User Stories

1. As a patient, I want to sign in once with my own Elation patient login, so that my agent can
   read my record without my password ever reaching it.
2. As a patient, I want my agent to list my conditions, medications, allergies, immunizations,
   visits and results, so that I can ask questions about my own care.
3. As a patient, I want my agent to read my visit notes, so that I can understand what was
   said and done.
4. As a patient, I want nothing written back to my record and nothing sent anywhere but
   Elation, so that the tool is safe to leave running.

## Implementation Decisions

### Overall shape

| Module | Role |
|---|---|
| `smart.py` | SMART discovery (`.well-known/smart-configuration`), PKCE, authorize URL, code exchange, refresh. Pure functions over an `httpx.AsyncClient`. |
| `tokens.py` | `TokenStore` protocol and `FileTokenStore`: one JSON file, mode 0600 in a 0700 directory, atomic replace. |
| `session.py` | `SmartSession`: hands out an access token, refreshing (and saving a rotated refresh token) a minute before expiry, behind a lock. |
| `login.py` | `LoopbackReceiver` (one-shot listener on 127.0.0.1) and `run_login`, which ties the browser sign-in together and checks `state`. |
| `fhir.py` | `FhirApi` protocol (the seam the tools use) and `HttpFhirClient`: bearer token, retry once after a refresh on 401, patient-scoped search across pages, attachments. |
| `summaries.py` | FHIR resource to short `RecordSummary`, observation values, patient profile, HTML to text. |
| `tools.py`, `server.py` | The six read-only MCP tools and the server. |
| `cli.py` | `login`, `status`, `logout`, `serve`. |

A new tool touches `tools.py` (and `summaries.py` if it needs a new shape) and calls only
`FhirApi`.

### Authentication

- **Public client with PKCE `S256`.** A secret in a file on the patient's own machine adds
  nothing over PKCE, and Elation's SMART configuration lists `client-public`.
- **Scopes:** `openid fhirUser launch/patient offline_access patient/*.read` by default
  (SMART v1 syntax; Elation's configuration lists both `permission-v1` and `permission-v2`).
  `--scope` overrides them.
- **Redirect:** `http://127.0.0.1:<port>/callback`, fixed port 8765 by default because the
  redirect URI must match the registered one exactly.
- **Tokens:** a file, not the desktop keychain, because the server refreshes on its own and
  must save rotated refresh tokens with no person present (headless agent hosts included).
  Token values are `SecretStr`, never logged or printed; `status` shows only expiry and scope.
- **`state`** is 256 random bits and checked on return; an `error` from the redirect is echoed
  only as its leading OAuth error-code characters.

### Data access

- Every search adds `patient=<id from the token response>`; the agent cannot ask for anyone
  else. `read` validates the type against the (g)(10) resource list and the id against FHIR's
  id syntax, so an argument can never become a path.
- Paging follows `next` links only on the same base URL, so the bearer token never goes to
  another host; the same rule refuses attachments stored elsewhere. Up to 20 pages of 100.
- Date filters (`since`) are applied on our side for `list_records`, because the date search
  parameter differs by resource type and server support is unconfirmed. Observations also send
  `date=ge...`, which US Core requires servers to support with `patient` and `category`.
- Logs record the resource path without its query, so the patient id stays out of logs.

### Registration

Elation's help center (FHIR articles, read 2026-12-11) says apps are registered by contacting
Elation with the app name, type (public, confidential or backend) and redirect URIs; there is
no self-service portal or dynamic registration endpoint. The production FHIR base is
`https://fhir.elationemr.com/fhir`, the sandbox `https://sandbox.fhir.elationemr.com/fhir`.

Elation's "getting started" page also mentions a signed API license, possible monthly fees and
the practice's written consent. Those read as terms for practice and population apps. For a
patient's own app, 45 CFR 170.404(b)(1) requires a certified API developer to verify an API
user within ten business days and register the app within five business days after that, and
limits the fees it may charge. Whether Elation treats a single patient's personal app that way
is the main open question (see ROADMAP.md).

### Rejected: scraping the patient portal

The Passport terms forbid "any robot, spider, scraper or other automated means" and reverse
engineering. The certified API is also the sturdier interface.

### Tooling and code style

- Python 3.14+, uv for environments, hatchling build with the version read from
  `__version__`.
- Async for all I/O, Google-style docstrings, strict annotations throughout (`X | None`, never
  `Optional`; built-in generics such as `list[]`).
- ruff (lint and format, line length 100, including the `S` security and `PT` pytest
  rules), ty (type check, warnings are errors), rumdl
  (Markdown), taplo (TOML), all through pre-commit. Settings live in `pyproject.toml`, except
  taplo's, which live in `.taplo.toml`.
- pytest with branch coverage held at 100%. hatch scripts: `hatch test`,
  `hatch fmt`, `hatch run types`, `hatch run hooks`, `hatch run check`, `hatch build`.
- American English everywhere. Conventional-commit messages.
- GitHub Actions: pre-commit job, test job on Linux and macOS, build job that installs the
  wheel into a clean environment. A `v*` tag publishes a GitHub release (not to PyPI) after
  checking that the tag matches `__version__`. Dependabot runs weekly for Actions and Python.

## Testing Decisions

- Automated tests run against in-process fakes. Nothing in the suite contacts a real
  service.
- Branch coverage is held at 100%; a line that cannot be tested is excluded with
  `# pragma: no cover` and a reason.
- What can only be verified by hand is listed in ROADMAP.md under "Confirm against the real
  thing", with the command to run.

## Out of Scope

What this project deliberately does not do, each with the reason.

- **Writing to the record** (messages, appointment requests, forms). The certified API is
  read-only for patients, and a write needs a separate decision.
- **Practice-side Elation REST API.** Its credentials belong to practice administrators.
- **Bulk export** (`Group/$export`). That is for population access, not one patient.
- **Publishing to PyPI.** Releases are GitHub releases only. If the package is ever
  published, add a trusted-publishing job to the release workflow.

## Further Notes

- Elation's live SMART configuration (production, read 2026-12-11) lists
  `context-standalone-patient`, `client-public`, `permission-offline`, `permission-patient`,
  PKCE `S256` only, grant types `authorization_code` and `client_credentials`, and no
  registration endpoint. The issuer is an Okta authorization server on `sso.app.elationemr.com`.
- Elation documents access tokens of about an hour and refresh tokens valid for 90 days that
  must be used within that window.
- None of this has run against Elation yet; see "Confirm against the real thing" in
  ROADMAP.md.
