"""kit_load: the heavy kit's one module loader (#800 item 5).

A kit file loads another kit file with load(name, rel, __file__): rel ('lib/capacity_rule.py',
'common/machine_file.py') is looked up in the kit that holds the asking file (the installed version folder), then
next to that kit in the repository (fork-kit/<rel>), so a copy of the kit (a test's red-check copy, an older release)
always loads its own files. Each module comes fresh (not shared through sys.modules). The asking file finds this one
by putting its own lib folder first on sys.path (it runs with -I, so nothing else is there) and dropping a kit_load
of another kit copy from sys.modules (a test process loads several copies), so it always runs its own kit's loader:

    sys.path[:] = [LIB] + [p for p in sys.path if p != LIB]
    if os.path.dirname(getattr(sys.modules.get('kit_load'), '__file__', None) or '') != LIB:
        sys.modules.pop('kit_load', None)
    import kit_load
"""
import importlib.machinery, importlib.util, os


def kit_of(near):
    """The kit folder of a kit file (its bin/, lib/ or sbin/ is one level down), links resolved."""
    return os.path.dirname(os.path.dirname(os.path.realpath(near)))


def installed_kit(near):
    """The kit installed now (#2886): for a kit in an install's version folder (<base>/versions/<sha>), the one
    <base>/current names, read again at each call, since the kit may be replaced while a job waits; else, or when
    current is missing or names no kit with a bin/heavy, the kit of near itself."""
    kit = kit_of(near)
    versions = os.path.dirname(kit)
    if os.path.basename(versions) != 'versions':
        return kit
    current = os.path.realpath(os.path.join(os.path.dirname(versions), 'current'))
    return current if os.path.isfile(os.path.join(current, 'bin', 'heavy')) else kit


def load(name, rel, near):
    """The module rel of the kit that holds the file near, loaded under name; ImportError when it is in neither
    place."""
    kit = kit_of(near)
    for path in (os.path.join(kit, rel), os.path.join(os.path.dirname(kit), rel)):
        if os.path.isfile(path):
            loader = importlib.machinery.SourceFileLoader(name, path)
            mod = importlib.util.module_from_spec(importlib.util.spec_from_loader(name, loader))
            loader.exec_module(mod)
            return mod
    raise ImportError(f'{rel} not found in {kit} or next to it')
