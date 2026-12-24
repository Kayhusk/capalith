# Contributing to Capalith

Thanks for looking. Capalith is a young project, so the most useful things you can send are clear bug reports, small fixes and test cases. This checkout prepares the 0.3.0 public beta for native Windows and Linux on x86_64 and macOS on Apple silicon, with Python 3.11 or 3.12. See the [platform coverage and limits](README.md#connect-and-use) and the [version and upgrade policy](README.md#versions-and-upgrades).

## Before you start

- **A bug or an idea:** open an issue first for anything bigger than a typo or a one-line fix. It saves you work if the change doesn't fit.
- **A security problem:** don't open an issue. Follow [SECURITY.md](SECURITY.md).
- **Behaviour in the README is a promise.** If your change alters what a command prints, what a status word means or what a setting does, the README, `docs/` and the [CHANGELOG](CHANGELOG.md) change in the same pull request.

## Set up

You need Python 3.11 or 3.12 and SQLite with FTS5. The example below is for Linux with Python 3.11, from a clone of the repository. For another supported platform or Python version, use the corresponding pinned requirement file named in [CI](.github/workflows/ci.yml) and your platform's virtual-environment activation command.

```bash
python3.11 -m venv .venv
. .venv/bin/activate
python -m pip install --require-hashes -r requirements.txt
```

The requirement files pin every dependency by hash. `requirements.txt` is the Linux Python 3.11 file; use the file for your platform and interpreter when you work on the code.

The search model is only needed to try the program by hand, not to run the tests: `python -m capalith.semantic provision` downloads it once (see the README).

## Run the tests

Run the suite with warnings treated as errors, as CI does on each native platform:

```bash
python -W error -m unittest discover -s tests -v
```

`-W error` turns every warning into a failure, so a new warning is a test failure.

## What a change needs

For an exact development wheel, use the declared build backend and native fixed timestamps; [the reproducible-wheel recipe](docs/building.md) gives both the normal PEP 517 frontend command and a direct-backend command with a hash-checked build-only install. Do not compare version strings alone or rewrite a built archive to make its hash match.

1. **A test** for any change in behaviour: it fails without your change and passes with it. Put it in `tests/`, in the style of the neighbouring tests (standard `unittest`, no new test framework). A pull request that only changes documentation needs no test; say so in the description.
2. **The whole suite green** with the command above.
3. **Docs and changelog** updated where behaviour changes (see above). Write for a person who has never seen the project; say what you measured and what you did not check.
4. **One concern per pull request**, with a description that says what changed and why. Fill in the pull request template.

### Dependencies and CI actions

- Every dependency is pinned with a hash. Don't add a runtime dependency without opening an issue first: the project records each one's licence and source in `DEPENDENCIES.json` and `THIRD_PARTY_NOTICES.md`, and a new one needs a licence check.
- If you change a pin in `requirements.txt`, regenerate the other platforms' files with `python tools/lock_hashes.py`.
- GitHub Actions in `.github/workflows` are pinned to a full commit with the version in a comment; `python tools/check_action_pins.py` checks it.

## What won't be accepted yet

- **Support claims beyond the documented platforms.** Native Windows x86_64, macOS arm64 and Linux x86_64 with Python 3.11 and 3.12 are supported. CI runs the platform-appropriate full suite, pinned dependency installation and default-model download and embedding for each combination; failures fail the workflow. Linux Python 3.13 and WSL2 remain experimental. The [README](README.md#connect-and-use) names the coverage and unverified limits. Fixes that extend platform coverage are welcome; changing support claims is the maintainers' step.
- **New network use.** Indexing and search of local folders run locally. The network is used only where the README says: the one-time model download (`capalith-model provision`), fetching a configured Git branch or tag for a Git source, and the optional AI ranking, which is off unless the user turns it on. A change that adds another use needs an issue first and is unlikely to be accepted.
- **Changes that make Capalith install, activate or edit a host's skills.** Capalith finds and ranks skills and says where to read them; the host keeps control of loading. It reads the settings file and never writes it.

## Pull requests

Fork the repository, make a branch, push it, and open a pull request against `main`. A maintainer will review it and reply in the pull request.

By contributing you agree that your contribution is licensed under the project's [MIT License](LICENSE). Please follow the [code of conduct](CODE_OF_CONDUCT.md).
