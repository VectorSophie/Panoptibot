# Panoptibot documentation

**Use it**
- [README](../README.md#run-it): install, configure, run, check.
- [Privacy](privacy.md): what is collected, what never is, opting out.
- [v1 deployment guide](migration-guide.md): Neo4j, systemd and Docker setup for the version on `master`. Replaced
  by the 2.0 runbook (`docs/deploy.md`) in the foundation plan's last task.

**Understand it**
- [Architecture](architecture.md): repository layout, v1, the 2.0 foundation.
- Specs, one per stage of 2.0 ([all specs and plans](superpowers/)):
  1. Foundation: [spec](superpowers/specs/2026-12-09-panoptibot-2-foundation-design.md),
     [plan](superpowers/plans/2026-12-09-panoptibot-2-foundation.md). Not implemented yet.
  2. Analysis core: episodes, lore evolution, chronicle, culture atlas, the model program. Not written; its
     starting decisions are in [spec 1, section 11](superpowers/specs/2026-12-09-panoptibot-2-foundation-design.md#11-carried-into-spec-2-decided-2026-12-09-binding-input).
  3. Public surface: The Weekly Observer, recall, time capsule. Not written.
- Analysis methods, models and evaluation: none run yet. They get pages here with spec 2, holding only measured
  results.

**History**
- [Devlog](DEVLOG.md): what was built, tried, dropped and decided, newest at the bottom.

**Work on it**
- [CLAUDE.md](../CLAUDE.md): commands and rules for agents and contributors.
- `dev/check.sh`: tests, compile, entry points, package build, doc links. Run before every commit.
