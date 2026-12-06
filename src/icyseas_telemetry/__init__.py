"""Compatibility imports for the former icyseas_telemetry package.

New code should import icyseas_ias. Legacy submodule imports resolve to the same
module objects, preserving class identity and avoiding duplicate service state.
"""
from importlib import import_module, util
from importlib.abc import Loader, MetaPathFinder
import sys

from icyseas_ias import Archive, __version__

__all__ = ["Archive", "__version__"]


class _LegacyLoader(Loader):
    def __init__(self, canonical, spec):
        self.canonical = canonical
        self.spec = spec

    def create_module(self, spec):
        return import_module(self.canonical)

    def exec_module(self, module):
        module.__spec__ = self.spec
        module.__loader__ = self.spec.loader
        module.__package__ = self.spec.parent

    def get_code(self, fullname):
        # Also support python -m icyseas_telemetry and benchmark workers.
        return self.spec.loader.get_code(self.canonical)


class _LegacyFinder(MetaPathFinder):
    def find_spec(self, fullname, path=None, target=None):
        if not fullname.startswith("icyseas_telemetry."):
            return None
        canonical = "icyseas_ias" + fullname[len("icyseas_telemetry"):]
        spec = util.find_spec(canonical)
        if spec is None:
            return None
        return util.spec_from_loader(fullname, _LegacyLoader(canonical, spec),
                                     is_package=spec.submodule_search_locations is not None)


sys.meta_path.insert(0, _LegacyFinder())
