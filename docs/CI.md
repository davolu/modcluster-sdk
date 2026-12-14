# Continuous integration

The workflows are in `docs/workflows/`. GitHub only accepts pushes to `.github/workflows/` from a token with the `workflow` scope, so activate them with `git mv docs/workflows/*.yml .github/workflows/` from an account that has it.

- Python tests (3.9 and 3.13), JavaScript and the C core run in `ci.yml`, and the prebuilt-runtime wheels in `wheels.yml`:

- `ci.yml`: C core, Python (3.9 and 3.13) and JavaScript tests on every push and pull request.
- `wheels.yml`: builds the sdist and one platform wheel per OS and architecture (Linux x86-64 and ARM64 in glibc and musl, macOS Intel and Apple silicon, Windows x86-64). Each wheel bundles the precompiled App Builder runtime, is tested inside its build environment, and is then installed in a fresh venv with every compiler hidden (`python/tools/smoke_runtime.py`). It never publishes.
- `publish-pypi.yml`: manual dispatch only. Builds everything, then uploads to PyPI with trusted publishing after you type `publish` and approve the `pypi` environment. No token is stored in the repo.

Local wheel with the bundled runtime (needs a C compiler on the build machine only):

```bash
cd python
MODCLUSTER_BUILD_RUNTIME=1 python -m pip wheel . --no-deps -w /tmp/wheels
```
