# Matching a development wheel

Build the exact reviewed source with its declared backend and a fixed ZIP timestamp. A wheel hash includes ZIP metadata and backend-generated metadata, not just the Python files: equal source bytes alone do not imply equal archives.

The build backend and its version live in pyproject.toml under build-system.requires. Use the supported Python 3.11 environment and a native PEP 517 frontend that installs those declared requirements, with no runtime dependency or host installation change:

```bash
SOURCE_DATE_EPOCH=0 python -m build --wheel
```

The frontend build must already be available in the operator's build environment. It creates a build environment for the declared backend. SOURCE_DATE_EPOCH is the backend's native reproducible-timestamp input; zero is clamped to the ZIP format's earliest date. Use this same value in both builds, including after a squash merge with identical source. A commit's timestamp can differ between reviewed and merged commits, so it is not this recipe's timestamp source.

When a build frontend is absent but the declared backend is already installed, the same public PEP 517 hook can be checked directly from the clean repository root. This command verifies the installed backend against the source declaration before building; it installs nothing:

```bash
SOURCE_DATE_EPOCH=0 .venv/bin/python -c '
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

Keep the source bytes, backend, interpreter/platform, compression runtime and tracked file modes the same when comparing full wheel hashes. The initial check used Linux CPython 3.11.17, the declared setuptools backend and zlib 1.3.2. Two exact source archives were extracted independently and given different file timestamps. Without SOURCE_DATE_EPOCH their whole-wheel hashes differed while every member's payload matched; with SOURCE_DATE_EPOCH=0 their complete bytes matched. This demonstrates native timestamp normalization in that environment, not arbitrary cross-platform/interpreter/zlib reproducibility. No new builder, archive-rewriting step or dependency was added.

Record the candidate, tree, backend/interpreter/compression versions and full-wheel digest with its evidence. The unreleased package can still say 0.2.2, so never identify such a development build by version alone. A different hash from an earlier timestamped wheel is expected; compare exact member payloads and the build environment before attributing it to code drift. Source archives are not claimed reproducible by this wheel-only recipe. Publication and installation remain the release owner's work.

Native contracts: [PyPA build, reproducible builds](https://build.pypa.io/en/stable/explanation/how-it-works.html#reproducible-builds) and [wheel's SOURCE_DATE_EPOCH implementation](https://github.com/pypa/wheel/blob/main/src/wheel/wheelfile.py).
