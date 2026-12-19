# Code is the only source of truth: never read docs or comments to learn behavior

## Rule
1. To learn what code does, read executable code, config files (Dockerfile, *.toml, Caddyfile, alembic, package.json, compose) and tests. Do not read `docs/`, `zdocs/`, review or plan `*.md`, READMEs, PDFs, or code comments for that purpose.
2. Files in `memory/rules/` are instructions, not documentation: obey them.
3. Every brief handed to a discovery or coding subagent includes this rule verbatim.
4. A claim whose only source is a doc or comment must not appear as fact in a report or plan; mark it unverified or omit it.
5. If code and a doc disagree, code wins; do not consult docs to check behavior.
