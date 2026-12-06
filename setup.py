"""Keep rebuilt wheels free of assets from an older Explorer compilation."""
from pathlib import Path
import shutil

from setuptools import setup
from setuptools.command.build_py import build_py


class BuildPy(build_py):
    def run(self):
        # Setuptools otherwise keeps obsolete content-hashed JavaScript in
        # build/lib when a second wheel follows a changed frontend build.
        generated = Path(self.build_lib) / "icyseas_telemetry" / "explorer_static"
        if generated.exists():
            shutil.rmtree(generated)
        super().run()


setup(cmdclass={"build_py": BuildPy})
