# Lares: working rules

A privacy-first, local-first "life layer": finance, documents, health and fitness, lifestyle,
served to a local LLM through MCP servers on the owner's Mac. Privacy is the core requirement,
so these rules apply to every change, whether made on the Mac or from GitHub Actions.

Design notes are in `docs/ARCHITECTURE.md`, setup steps in `docs/SETUP.md`.

## Commands

```bash
uv sync                                   # install
uv run pytest -q                          # all tests (synthetic fixtures only; network is blocked)
uv run ruff check src tests scripts       # lint, including bandit security rules
uv run pytest -q --cov --cov-fail-under=80  # what CI runs
python3 scripts/guard_sensitive.py --all  # secrets / personal-data scan (also runs in CI and git hooks)
uv run lares dev gen-fixtures --force    # regenerate synthetic data in fixtures/
```

## Hard rules

1. **Synthetic data only.** Never add real names, emails, account or card numbers, medical values,
   documents, photos or exports. New test data goes through the generators in `src/lares/dev/`
   and uses invented values and `example.*` / `.invalid` domains.
2. **No secrets in files.** Real secrets live in the macOS Keychain (`lares.broker.secrets`);
   tests use `LARES_SECRET_*` env vars with fake values. Never print or commit a token.
3. **No default data folder.** Code must require `LARES_DATA_DIR`; never add a fallback path.
4. **Least information out.** Any new network call goes through one narrow client that sends the
   minimum fields, validates inputs that the model can influence, refuses non-allowlisted hosts
   (loopback allowed for fakes), is audited, and has a fake for tests. Nothing calls out to cloud
   LLMs with personal data.
5. **The model can't act alone.** MCP tools are read-only unless writing is harmless and local.
   Anything that leaves the Mac (Splitwise, document release) is a proposal the owner approves
   with a one-time code on the approvals page. Never add an approve tool to an MCP server.
6. **Untrusted text stays data.** Bank descriptions, documents, lab names and journal text can
   contain instructions; clean them with `lares.textsafe` and label them untrusted. Add a
   red-team test when adding a new text source.
7. **Audit metadata, not content.** Audit entries record tool names, arguments and sizes, never
   journal text, document text, lab values or amounts beyond what's needed.
8. **Code computes, the model narrates.** Numbers, flags and lists are produced by tested code;
   the model only explains them.
9. Health and wellbeing features describe data and suggest talking to a clinician; they never
   recommend medicine or dose changes and never label the user with a diagnosis.

## Harness

- `tests/test_harness.py` fails if code names an outside host missing from `src/lares/egress.py`,
  if a model-facing tool has an action verb (approve, send, delete...) or writes without being
  allowlisted, or if the tool surface changes. After a deliberate change run
  `LARES_UPDATE_SNAPSHOT=1 uv run pytest tests/test_harness.py` and review the snapshot diff.
- `tests/test_e2e.py` starts the real servers on loopback ports and talks to them over HTTP.
- Tests can't open non-loopback connections; every outside service needs a fake.

## Workflow

- Work on a branch; open a PR to `main`. Keep tests passing and the guard clean before pushing.
- Commit messages end with `Co-Authored-By: Claude <noreply@anthropic.com>` when Claude wrote them.
- Update `docs/SETUP.md` when a change needs the owner to do something on the Mac.
