"""Classes of data: which fields of a model are personal, pay, medical….

A module declares them in ``addons/<layer>/<module>/security/data.py`` (Odoo
never imports it) — next to ``roles.py`` and ``ir.access.csv``::

    from pydacc.spec import data_class

    DATA = (
        data_class("hrm.employee", "pdn", fields=("birthday", "passport_id", "inn")),
        data_class("hrm.employee", "pay", fields=("salary",), note="..."),
    )

A field no class names is ``general``. A module that extends the model (a country
module adding fields) declares its own fields with its own ``data_class`` — the
declarations of all modules add up. The classes themselves are a vocabulary of the
project (``[roles] data_classes``, default ``general``/``pdn``/``pay``/``medical``).
The access contract (:mod:`pydacc.contract`) says which roles ``sees`` which classes
of a model; the code computes that a role that may read the model reads them all.
"""

from __future__ import annotations

import importlib.util
from dataclasses import dataclass, field, replace
from pathlib import Path

from .modelinfo import ModelIndex
from .roles import RolesFile, discover_roles
from .spec import DataClass

DATA_FILENAME = "data.py"


def discover_data(root: Path, skip_layers: tuple[str, ...] | list[str] = ()) -> list[RolesFile]:
    """Every ``addons/<layer>/<module>/security/data.py`` (layers in ``skip_layers`` excluded)."""
    return discover_roles(root, skip_layers, DATA_FILENAME)


def load_data_file(f: RolesFile) -> list[DataClass]:
    """Execute a data file (compiled from source) and return its ``DATA`` stamped with the module."""
    spec = importlib.util.spec_from_file_location(f"pydacc_data_{f.layer}_{f.module}", f.path)
    if spec is None:
        raise ImportError(f"cannot load {f.rel}")
    module = importlib.util.module_from_spec(spec)
    exec(compile(f.path.read_text(encoding="utf-8"), str(f.path), "exec"), module.__dict__)
    data = getattr(module, "DATA", None)
    if data is None:
        raise ValueError("defines no DATA")
    items = list(data)
    for item in items:
        if not isinstance(item, DataClass):
            raise TypeError(f"DATA must contain data_class(…), got {type(item).__name__}")
    return [replace(item, module=f.module) for item in items]


@dataclass
class DataRegistry:
    """The declared classes: model -> class -> field -> declaring module."""

    classes: dict[str, dict[str, dict[str, str]]] = field(default_factory=dict)

    def declared(self, model: str) -> list[str]:
        """The classes of a model that name at least one field (sorted, without ``general``)."""
        return sorted(self.classes.get(model, {}))

    def fields(self, model: str, cls: str) -> list[str]:
        return sorted(self.classes.get(model, {}).get(cls, {}))


def load_data_registry(
    root: Path, files: list[RolesFile], vocabulary: tuple[str, ...], index: ModelIndex,
) -> tuple[DataRegistry, list[str], list[str]]:
    """(registry, hard problems, soft warnings): a class outside the vocabulary, a model
    the project does not know, a field in two classes, a field the model does not have."""
    reg = DataRegistry()
    hard: list[str] = []
    soft: list[str] = []
    owner: dict[tuple[str, str], tuple[str, str]] = {}      # (model, field) -> (class, rel)
    for f in files:
        try:
            items = load_data_file(f)
        except Exception as exc:  # noqa: BLE001 — report, don't crash
            hard.append(f"{f.rel}: {exc}")
            continue
        for dc in items:
            label = f"{f.rel}: data_class {dc.model} {dc.cls}"
            if dc.cls not in vocabulary:
                hard.append(f"{label}: unknown class (the project's classes: {', '.join(vocabulary)}; "
                            "[roles] data_classes in pydacc.toml)")
                continue
            have = index.fields_of(dc.model)
            if have is None:
                hard.append(f"{label}: unknown model {dc.model!r} (no class of the project declares or extends it)")
                continue
            known, complete = have
            for name in dc.fields:
                if name not in known:
                    (hard if complete else soft).append(
                        f"{label}: field {name!r} is not declared on {dc.model}"
                        + ("" if complete else " in the project's code (a parent comes from outside the project: cannot verify)")
                    )
                prior = owner.get((dc.model, name))
                if prior and prior[0] != dc.cls:
                    hard.append(f"{label}: field {name!r} is already of class {prior[0]!r} ({prior[1]})")
                    continue
                owner[(dc.model, name)] = (dc.cls, f.rel)
                reg.classes.setdefault(dc.model, {}).setdefault(dc.cls, {})[name] = f.module
    return reg, hard, soft

