"""Read ``doc_tools/kinds/*.yaml``: the kind files, which are the source.

One file is one content kind. ``content_kind.KIND_MAPPING`` is built from what
this module returns, so a kind exists because its file does. The files under
``registry/content_kinds/`` are generated from that table for the platform and
carry only the fields the platform takes.

EVERY FILE IS CHECKED WHEN THIS MODULE'S CALLER IS IMPORTED, and a file that
fails stops the import (architect ruling 2026-12-20: "a bad kind file stops
the code location loading"). The error names the file and the key. Nothing is
skipped and nothing is defaulted around: a kind that half-loads is a kind
whose drops halt, or worse run, for a reason no log line explains.

What is checked here, without importing a pass or a model client:

- the file is one YAML mapping, with no key written twice;
- its name is its ``kind_source_value``;
- every key is known, every required key is present, every value has its type;
- no two files declare the same ``kind``;
- every pass name has one of the two shapes, and exists: a Python pass in a
  module file the one lookup admits (``pass_names.candidate_files``), a model
  pass as a method of the generated client. A name listed as unbuilt is
  exempt, because that list is the admission that it does not exist.

What is NOT checked here, on purpose: the shape rules the SDK's registration
model owns (an event row against a document row, a non-empty pass list). The
generator builds every row through that model and CI runs it; a second copy of
those rules here would be a second source of truth.

A pass entry is a NAME and nothing else in this version. Parameters,
dependencies and conditions are refused as unknown until the dispatcher can
honour them: a key the file may carry and nothing executes is a declaration
that lies.

This module imports nothing from the package but ``pass_names``, because it
runs while ``content_kind`` is still being imported.
"""
from __future__ import annotations

import re
from functools import lru_cache
from pathlib import Path
from typing import Iterable, Optional

import yaml

from doc_tools.utils import pass_names

_PKG_ROOT = Path(__file__).resolve().parents[1]

#: The directory the kind files live in. Shipped in the wheel (pyproject's
#: package-data), because the code location cannot load without it.
KINDS_DIR = _PKG_ROOT / "kinds"

#: The generated model client. A model pass exists if it is a method here.
#: Read as text: importing the client pulls in runtime configuration.
BAML_CLIENT = _PKG_ROOT / "baml_client" / "sync_client.py"

BRANCHES = ("document", "event")

_STR = "text"
_OPT_STR = "text or null"
_STR_LIST = "a list of text"

#: key -> (required, type). The order is the order a file is written in.
KEYS: dict[str, tuple[bool, str]] = {
    "kind_source_value": (True, _STR),
    "kind": (True, _STR),
    # Required and nullable: "this kind declares no domain" is an assertion
    # (2026-10-02 ruling), so it is written, never left out.
    "domain_type": (True, _OPT_STR),
    "passes": (True, _STR_LIST),
    "outputs": (True, _STR_LIST),
    "target_ontology_class": (True, _STR),
    # Required, and may be "": "not a model extractor" is written, not implied.
    "extractor_config": (True, _STR),
    "baml_function": (True, _STR),
    "ingress_prefix": (False, _OPT_STR),
    "file_suffixes": (False, _STR_LIST),
    "identity_field": (False, _OPT_STR),
    "seeds_workflow": (False, _OPT_STR),
    "branch": (False, _STR),
    "refresh": (False, "a mapping or null"),
}

#: May be the empty string: "not a model extractor" is written as "".
_MAY_BE_EMPTY = ("extractor_config", "baml_function")

REFRESH_KEYS: dict[str, bool] = {"url_template": True, "method": False, "auth": False}

_PYTHON_PASS = re.compile(r"^[a-z][a-z0-9_]*\.[A-Za-z_][A-Za-z0-9_]*$")
_MODEL_PASS = re.compile(r"^[a-z][a-z0-9_]*\.baml::[A-Za-z_][A-Za-z0-9_]*$")


class KindFileError(Exception):
    """A kind file that cannot be loaded. Raised at import; never caught here."""

    def __init__(self, file: str, key: str, message: str):
        self.file, self.key, self.message = file, key, message
        where = f"{file}: {key}" if key else file
        super().__init__(f"kind file {where}: {message}")


class _NoDuplicateKeys(yaml.SafeLoader):
    """SafeLoader, except that a key written twice is an error, not last-wins."""


def _mapping(loader: _NoDuplicateKeys, node: yaml.MappingNode, deep: bool = False):
    seen: set = set()
    for key_node, _ in node.value:
        key = loader.construct_object(key_node, deep=deep)
        if key in seen:
            raise yaml.constructor.ConstructorError(
                None, None, f"key {key!r} is written twice", key_node.start_mark)
        seen.add(key)
    return yaml.SafeLoader.construct_mapping(loader, node, deep=deep)


_NoDuplicateKeys.add_constructor(
    yaml.resolver.BaseResolver.DEFAULT_MAPPING_TAG, _mapping)


def _is_text(value: object, *, empty_ok: bool = False) -> bool:
    return isinstance(value, str) and (empty_ok or bool(value.strip())) \
        and value == value.strip()


def _check_type(file: str, key: str, value: object) -> None:
    kind = KEYS[key][1]
    if kind == _STR:
        if not _is_text(value, empty_ok=key in _MAY_BE_EMPTY):
            raise KindFileError(file, key, "must be text, not blank and not padded")
    elif kind == _OPT_STR:
        if value is not None and not _is_text(value):
            raise KindFileError(file, key, "must be text or null, not blank and not padded")
    elif kind == _STR_LIST:
        if not isinstance(value, list) or not all(_is_text(v) for v in value):
            raise KindFileError(file, key, "must be a list of text, none blank or padded")
        if len(set(value)) != len(value):
            raise KindFileError(file, key, "lists the same value twice")
    else:  # refresh
        if value is not None and not isinstance(value, dict):
            raise KindFileError(file, key, "must be a mapping or null")


@lru_cache(maxsize=None)
def _text(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def python_pass_exists(dotted: str) -> bool:
    """True if some module the one lookup admits binds the pass's symbol.

    Read as text. Importing the module would prove more and cannot be done
    here: this runs inside the import of ``content_kind``, which every pass
    module imports. Whether the symbol is callable, a class, or ambiguous is
    the dispatcher's question and ``tests/test_passes_registry.py``'s.
    """
    namespace, _, symbol = dotted.rpartition(".")
    name = re.escape(symbol)
    bound = re.compile(
        rf"^(?:(?:async\s+)?def\s+{name}\s*\(|class\s+{name}\b|{name}\s*(?::[^=\n]*)?="
        rf"|(?:from\s+\S+\s+)?import\s[^\n]*\b{name}\b)", re.MULTILINE)
    return any(bound.search(_text(path))
               for _, path in pass_names.candidate_files(namespace))


def model_pass_exists(dotted: str) -> bool:
    """True if the generated client has a method of the pass's function name."""
    function = dotted.rpartition("::")[2]
    if not BAML_CLIENT.is_file():
        return False
    return bool(re.search(rf"^\s*def\s+{re.escape(function)}\s*\(",
                          _text(BAML_CLIENT), re.MULTILINE))


def _check_pass(file: str, name: str, unbuilt: frozenset[str]) -> None:
    if _MODEL_PASS.match(name):
        exists = model_pass_exists
    elif _PYTHON_PASS.match(name):
        exists = python_pass_exists
    else:
        raise KindFileError(
            file, "passes",
            f"{name!r} is neither <namespace>.<symbol> nor <file>.baml::<Function>")
    if name in unbuilt:
        return
    if not exists(name):
        raise KindFileError(
            file, "passes",
            f"{name!r} does not exist and is not listed as unbuilt")


def _check_refresh(file: str, value: Optional[dict]) -> None:
    if value is None:
        return
    for key in value:
        if key not in REFRESH_KEYS:
            raise KindFileError(file, "refresh", f"unknown key {key!r}")
    for key, required in REFRESH_KEYS.items():
        if key not in value:
            if required:
                raise KindFileError(file, "refresh", f"{key} is missing")
        elif not _is_text(value[key]):
            raise KindFileError(file, "refresh", f"{key} must be text")


def load_kind_file(path: Path, *, unbuilt: Iterable[str] = ()) -> dict:
    """One kind file as a checked plain mapping. Raises ``KindFileError``."""
    file = path.name
    try:
        raw = yaml.load(path.read_text(encoding="utf-8"), Loader=_NoDuplicateKeys)
    except (yaml.YAMLError, UnicodeDecodeError) as exc:
        problem = getattr(exc, "problem", None) or type(exc).__name__
        mark = getattr(exc, "problem_mark", None)
        line = f" at line {mark.line + 1}" if mark is not None else ""
        raise KindFileError(file, "", f"is not readable YAML: {problem}{line}") from None
    if not isinstance(raw, dict):
        raise KindFileError(file, "", "must be one mapping")
    for key in raw:
        if key not in KEYS:
            raise KindFileError(file, str(key), "unknown key")
    for key, (required, _) in KEYS.items():
        if key in raw:
            _check_type(file, key, raw[key])
        elif required:
            raise KindFileError(file, key, "is missing")
    if raw["kind_source_value"] != path.stem:
        raise KindFileError(file, "kind_source_value", "must be the file's own name")
    if raw.get("branch", "document") not in BRANCHES:
        raise KindFileError(file, "branch", f"must be one of {list(BRANCHES)}")
    for suffix in raw.get("file_suffixes", ()):
        if not suffix.startswith(".") or suffix != suffix.lower() or len(suffix) < 2:
            raise KindFileError(
                file, "file_suffixes", f"{suffix!r} must be lowercase and start with a dot")
    if raw.get("ingress_prefix") is not None and not raw.get("file_suffixes"):
        raise KindFileError(
            file, "file_suffixes", "is required when ingress_prefix is set")
    names = frozenset(unbuilt)
    for name in raw["passes"]:
        _check_pass(file, name, names)
    _check_refresh(file, raw.get("refresh"))
    return dict(raw)


def load_kind_files(directory: Optional[Path] = None, *,
                    unbuilt: Iterable[str] = ()) -> dict[str, dict]:
    """Every kind file in ``directory``, keyed by ``kind_source_value``.

    In file-name order, so the table's order does not depend on the
    filesystem. Raises ``KindFileError`` on the first file that fails.
    """
    directory = KINDS_DIR if directory is None else directory
    if not directory.is_dir():
        raise KindFileError(directory.name, "", "the kinds directory is missing")
    strays = sorted(p.name for p in directory.iterdir()
                    if p.is_dir() or p.suffix != ".yaml")
    if strays:
        raise KindFileError(
            strays[0], "", "is not a .yaml file; the kinds directory holds kind files only")
    paths = sorted(directory.glob("*.yaml"))
    if not paths:
        raise KindFileError(directory.name, "", "the kinds directory holds no kind file")
    unbuilt = tuple(unbuilt)
    rows: dict[str, dict] = {}
    kinds: dict[str, str] = {}
    for path in paths:
        row = load_kind_file(path, unbuilt=unbuilt)
        if row["kind"] in kinds:
            raise KindFileError(
                path.name, "kind", f"is also declared by {kinds[row['kind']]}")
        kinds[row["kind"]] = path.name
        rows[row["kind_source_value"]] = row
    return rows
