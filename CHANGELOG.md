# Changelog

All notable changes to this project are recorded here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/); the versioning is
described in `VERSIONING.md`.

## [Unreleased]

## [0.2.0] — 2026-12-22

### Added

- `sigrix-launcher skills`: one MCP server for every skill the token's account
  holds. Each skill is a tool, described as the skill is, that answers with its
  instructions, and a prompt for using it by hand; `read_skill_file` reads the
  files the instructions name. Past 20 skills, `find_skill` and `use_skill` take
  the place of a tool each. A skill is read from Sigrix at each use and is never
  written to disk, so a refund ends it at the next use, and a skill bought while
  the server runs is announced to the client. Two skills of one name are each
  offered with a code after it that no other skill can be named into. It takes
  the account's token, not a runner token. `run` is unchanged.
- The package is typed: it ships `py.typed`, so a type checker reads its
  annotations, and CI checks them with `mypy --strict`. Two annotations were
  tightened to pass, and the file lock on Windows is chosen by `sys.platform`
  rather than `os.name`, which agree on every CPython; nothing a buyer runs
  behaves differently.
- Each release is installed back from PyPI by name after it is published, and
  the run fails if that version never arrives, reports another version, lacks
  `py.typed`, or its `sigrix-launcher` command does not answer with it. The
  build job runs the same checks against the wheel before the upload.
- `CODE_OF_CONDUCT.md`, issue forms and a pull request template, the set the
  other open repositories carry. Blank issues are off: a report is a defect or
  a change, and the links beside the forms send a security report to
  security@sigrix.io and a question about a listing or a purchase to Sigrix.
  Nothing in the package changes.

### Changed

- `sigrix-runtime` is pinned at 0.5.0, up from 0.1.0. The three modules a start
  uses, for the purchase check, the download and the connection, are the same
  file for file, so nothing a buyer sees changes.
- The README opens with badges for the PyPI release, the Python versions, CI
  and the licence, and a new *Where it fits* section names the projects a
  start passes through: sigrix-runtime, whose client code checks the
  purchase, and Postern, the protocol it speaks. The README is the PyPI page
  too, so the next release carries it there. Nothing a buyer sees at a start
  changes.
- The README carries the project's logo above its title, and readers in
  GitHub's dark mode are shown a version drawn for it. The README is the PyPI
  page too, so the next release carries the logo there. Nothing in the package
  changes.
- Dependabot opens one pull request per ecosystem instead of one per
  dependency. The branch ruleset only merges a pull request that is up to date
  with `main`, so each separate update merged put every other one behind.
  Nothing in the package changes.
- Every GitHub Action the workflows run is pinned to a commit, with its release
  named beside it, and Dependabot keeps those pins and the dev tools current.
  CI ends in one `ci-passed` job for the branch ruleset to require. Nothing in
  the package changes.

## [0.1.1] — 2026-09-27

### Changed

- The purchase check and the verified download come from the `sigrix-runtime`
  package, pinned at 0.1.0, instead of a copy of its client code carried in
  `sigrix_launcher._postern`. Its code is the copy's, so nothing a buyer sees
  changes; a start now installs that one package beside the launcher, and it
  has no dependencies of its own.

## [0.1.0] — 2026-09-23

First release, reading package format `1`.

### Added

- `sigrix-launcher run <seller>/<listing-id>`: check the purchase, fetch and
  verify the package, install it into an environment of its own and start the
  seller's server on stdio. Arguments after the identifier go to the server.
- A cache per listing: each version started, and the last purchase answer
  (with a fingerprint of the token), so a start offline inside the grace period
  uses the version installed last.
- The Postern reference runner's client code, copied in, for the purchase check
  and the verified download.
