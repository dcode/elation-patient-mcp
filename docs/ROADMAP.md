# Roadmap

Read this first when coming back to the project. The design and the reasons behind it are in
[DESIGN.md](DESIGN.md). Update this file in the same commit as the work it describes.

Last updated: 2026-12-11.

## Where things stand

- **Version:** 0.1.0, not yet tagged.
- **State:** feature-complete for a first try: browser sign-in, token refresh, six read-only
  tools. Tested only against an in-process fake with synthetic data; never run against Elation.
- **Blocked on:** a client id from Elation (see "Open questions").
- **Tests:** passing, 100% branch coverage. All hooks clean.
- **Next action:** the first item under "Next up".

## Done

- [x] Project: uv, hatch, ruff, ty, rumdl, taplo, pre-commit, pytest with branch coverage,
      CI on Linux and macOS, tag releases, Dependabot
- [x] Research Elation's patient-access API and registration (DESIGN.md, Registration)
- [x] SMART standalone patient launch: discovery, PKCE, loopback redirect, code exchange
- [x] Private token file and automatic refresh, retry once on HTTP 401
- [x] Tools: `connection_status`, `my_profile`, `list_records`, `list_observations`,
      `get_record`, `read_document`
- [x] CLI: `login`, `status`, `logout`, `serve`
- [x] Published to GitHub at `dcode/elation-patient-mcp` (public)

## Confirm against the real thing

Behavior that has automated tests but has never run against the real service, data or
environment. Give the exact command to run, and tick each one when it is checked.

With `ELATION_CLIENT_ID` set to the issued client id:

- [ ] Sign-in works with the loopback redirect: `uv run elation-patient-mcp login`
      (if Elation rejects `http://127.0.0.1`, see "Open questions").
- [ ] The token response includes `patient` and a `refresh_token`:
      `uv run elation-patient-mcp status` shows a patient id and "Can refresh: yes".
- [ ] `patient/*.read` is accepted, or find the scope list Elation wants.
- [ ] Each `list_records` kind returns data (CareTeam may require `status`; Goal and CarePlan
      may require `category` under US Core). Run the server under an MCP inspector:
      `npx @modelcontextprotocol/inspector uv run elation-patient-mcp serve`.
- [ ] `list_observations` with `category=vital-signs` and `category=laboratory`.
- [ ] `read_document` on a visit note: how Elation serves note content (inline, `Binary`,
      content type).
- [ ] A refresh after an hour, and that a rotated refresh token is saved.

## Next up

Rough order. Each item is one pull request or one focused commit.

1. Get a client id: ask Elation Health to register a public SMART app with redirect URI
   `http://127.0.0.1:8765/callback` for patient standalone launch (sandbox first if offered).
2. Work through "Confirm against the real thing" and fix what differs.
3. Extract text from PDF documents (pypdf), since scanned letters and outside records are
   often PDFs.
4. Revoke the token on `logout` when the server publishes a revocation endpoint.
5. Check that the first CI run on GitHub passes on Linux and macOS.

## Later

Ideas with enough shape to keep, not yet scheduled. Move an item to "Next up" when it is
ready to start, and record any design decision in DESIGN.md.

- Optional OS keychain token store (keyring) for desktop-only use.
- `list_medications` view that joins `MedicationRequest` with `Medication` references.
- Server-side date filters per resource type once confirmed against Elation.

## Open questions

Decisions waiting on information or on the owner. Remove an entry once it is answered, and
record the answer where it belongs (DESIGN.md or the code).

- Will Elation register a single patient's personal app, and on what terms? The ONC rule
  (45 CFR 170.404(b)(1)) suggests they must, within about three weeks, but their help pages
  describe a developer partnership flow. Ask them directly.
- Does Elation accept a loopback `http://127.0.0.1` redirect URI for a public client? If not,
  options are a custom-scheme or a small hosted https redirect page that hands the code back.
- Which practice's endpoint? Elation documents one shared production base URL; confirm the
  patient picker covers the patient's practice.
