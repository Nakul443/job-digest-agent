"""Test that all type annotations across the jobagent package resolve cleanly."""

import importlib
import inspect
import pkgutil

import jobagent


def test_annotations_resolve() -> None:
    """Walk every module in jobagent and verify inspect.get_annotations(..., eval_str=True) has no NameError."""
    errors: list[str] = []

    module_names = [jobagent.__name__]
    for mod_info in pkgutil.walk_packages(jobagent.__path__, prefix=f"{jobagent.__name__}."):
        module_names.append(mod_info.name)

    for mod_name in sorted(module_names):
        mod = importlib.import_module(mod_name)

        # Module-level functions and classes defined in this module
        for name, obj in inspect.getmembers(mod):
            if getattr(obj, "__module__", None) != mod_name:
                continue

            if inspect.isfunction(obj):
                try:
                    inspect.get_annotations(obj, eval_str=True)
                except NameError as exc:
                    errors.append(f"{mod_name}.{name}: {exc}")
            elif inspect.isclass(obj):
                try:
                    inspect.get_annotations(obj, eval_str=True)
                except NameError as exc:
                    errors.append(f"{mod_name}.{name}: {exc}")

                for m_name, m_obj in inspect.getmembers(obj):
                    if not (inspect.isfunction(m_obj) or inspect.ismethod(m_obj)):
                        continue
                    if getattr(m_obj, "__module__", None) != mod_name:
                        continue
                    try:
                        inspect.get_annotations(m_obj, eval_str=True)
                    except NameError as exc:
                        errors.append(f"{mod_name}.{name}.{m_name}: {exc}")

    assert not errors, "Unresolved type annotations found:\n" + "\n".join(errors)
