# Matching a development wheel

Build the exact reviewed source with its declared backend and a fixed ZIP timestamp. A wheel hash includes ZIP metadata and backend-generated metadata, not just the Python files: equal source bytes alone do not imply equal archives.

The build backend and its version live in pyproject.toml under build-system.requires. A native PEP 517 frontend can install those declared requirements:

```bash
SOURCE_DATE_EPOCH=0 python -m build --wheel
```

The frontend build must already be available in the operator's build environment. It creates a build environment for the declared backend; this command pins its version but does not enforce the archive hash below. SOURCE_DATE_EPOCH is the backend's native reproducible-timestamp input; zero is clamped to the ZIP format's earliest date. Use this same value in both builds, including after a squash merge with identical source. A commit's timestamp can differ between reviewed and merged commits, so it is not this recipe's timestamp source.

For a hash-checked backend, create a disposable build environment and install the build-only lock. It is derived from the backend requirement in pyproject.toml and records the universal wheel's SHA-256 from PyPI. Update both files together when changing the backend; the suite checks they agree.

```bash
python3.11 -m venv .build-venv
.build-venv/bin/python -m pip install --force-reinstall --require-hashes --only-binary=:all: -r requirements-build.txt
```

`--force-reinstall` checks the downloaded wheel even if the environment already has the same backend version. Use the environment's Python path on your platform (`.build-venv\Scripts\python.exe` on Windows). From the clean repository root, invoke the same public PEP 517 hook directly. This avoids an isolated frontend installing another, unchecked backend. The command verifies the installed backend version against the source declaration and installs nothing:

```bash
SOURCE_DATE_EPOCH=0 .build-venv/bin/python -c '
import tomllib
from importlib.metadata import version
from pathlib import Path
from setuptools.build_meta import build_wheel
requires = tomllib.loads(Path("pyproject.toml").read_text())["build-system"]["requires"]
if requires != ["setuptools==" + version("setuptools")]:
    raise SystemExit("Use the declared build backend in an isolated build environment")
print(build_wheel("dist"))
'
```

If the backend was already installed in another environment, the hook can run there too, but its version check alone does not prove the installed bytes came from the hashed wheel. Keep disposable environments outside tracked source. The build-only lock adds no runtime dependency and does not change ordinary consumer installs or PyPI publication.

Keep the source bytes, backend, interpreter/platform, compression runtime and tracked file modes the same when comparing full wheel hashes. The initial check used Linux CPython 3.11.17, the declared setuptools backend and zlib 1.3.2. Two exact source archives were extracted independently and given different file timestamps. Without SOURCE_DATE_EPOCH their whole-wheel hashes differed while every member's payload matched; with SOURCE_DATE_EPOCH=0 their complete bytes matched. This demonstrates native timestamp normalization in that environment, not arbitrary cross-platform/interpreter/zlib reproducibility. No new builder, archive-rewriting step or dependency was added.

Record the candidate, tree, backend/interpreter/compression versions and full-wheel digest with its evidence. A different hash from an earlier timestamped wheel is expected; compare exact member payloads and the build environment before attributing it to code drift. Source archives are not claimed reproducible by this wheel-only recipe. Publication and installation remain the release owner's work.

Native contracts: [PyPA build, reproducible builds](https://build.pypa.io/en/stable/explanation/how-it-works.html#reproducible-builds) and [wheel's SOURCE_DATE_EPOCH implementation](https://github.com/pypa/wheel/blob/main/src/wheel/wheelfile.py).

Hash contracts: [build-system requirements use dependency specifiers](https://packaging.python.org/en/latest/specifications/pyproject-toml/#declaring-build-system-dependencies-the-build-system-table); pip's `--hash` is a [requirements-file option](https://pip.pypa.io/en/stable/topics/secure-installs/#hash-checking-mode), not a version-specifier option in that list. A URL requirement can carry a hash fragment, but the build-only lock retains the ordinary version requirement for other installers.

## Published packages and the README install check

Version 0.3.0 is on [PyPI](https://pypi.org/project/capalith/) and on [GitHub](https://github.com/Kayhusk/capalith/releases/tag/v0.3.0), with the same wheel and source archive. The [publishing workflow](../.github/workflows/publish-pypi.yml) starts when a GitHub release is published. It checks the release's files against their `SHA256SUMS` and uploads those same files to PyPI; it builds nothing. Publish a version only by this route, and only after the native checks of the exact candidate, including the Mac README install and MCP check, have completed. `PACKAGE.md` is the description shown on PyPI, written for someone already reading the package there.

Both README install blocks use `uv tool install --python 3.11 capalith`. The stranger-install check has two passes. The public pass runs that command literally, so it installs the published package from PyPI. The candidate pass replaces only the package name with the wheel built from the checkout. Before either pass, the marked command must match the one in `tools/stranger-install.json` word for word; any difference stops the check before anything is installed. Do not skip the public pass.

Update the README's platform results only from an actual run, and keep the desktop and live-model limits.
