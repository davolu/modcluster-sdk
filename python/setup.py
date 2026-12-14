"""Packaging shim. The metadata lives in pyproject.toml.

Default build (pip install from the sdist, `python -m build`): a pure-Python wheel with no bundled binary, and the SDK compiles the
runtime on first use only if it must. CI sets MODCLUSTER_BUILD_RUNTIME=1: the cr4gen runtime is compiled into
modcluster/builder/runtime/bin/ and the wheel is tagged py3-none-<platform>, so users get the precompiled runtime and need no C compiler."""
import os
import sys

from setuptools import setup
from setuptools.command.build_py import build_py as _build_py
from setuptools.dist import Distribution

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
BUNDLE = os.environ.get("MODCLUSTER_BUILD_RUNTIME") == "1"
cmdclass = {}

if BUNDLE:
    from setuptools.command.bdist_wheel import bdist_wheel as _bdist_wheel

    class build_py(_build_py):
        def run(self):
            super().run()
            import mc_build_runtime

            mc_build_runtime.build(os.path.join(self.build_lib, mc_build_runtime.BIN_REL))

    class bdist_wheel(_bdist_wheel):
        def finalize_options(self):
            super().finalize_options()
            self.root_is_pure = False

        def get_tag(self):
            _py, _abi, plat = super().get_tag()
            return "py3", "none", plat

    class BinaryDistribution(Distribution):
        def has_ext_modules(self):
            return True

    cmdclass = {"build_py": build_py, "bdist_wheel": bdist_wheel}
    setup(cmdclass=cmdclass, distclass=BinaryDistribution)
else:
    setup()
