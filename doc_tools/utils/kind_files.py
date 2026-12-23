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

import ast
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
_PASS_LIST = "a list of passes"
_SUPPLY_LIST = "a list of vocabulary names"

#: key -> (required, type). The order is the order a file is written in.
KEYS: dict[str, tuple[bool, str]] = {
    "kind_source_value": (True, _STR),
    "kind": (True, _STR),
    # Required and nullable: "this kind declares no domain" is an assertion
    # (2026-10-02 ruling), so it is written, never left out.
    "domain_type": (True, _OPT_STR),
    "passes": (True, _PASS_LIST),
    "outputs": (True, _STR_LIST),
    "target_ontology_class": (True, _STR),
    # Left out, or "", when the kind names no extractor config. A name must
    # be one the loader can resolve: see ``EXTRACTOR_CONFIGS``.
    "extractor_config": (False, _STR),
    # Required, and may be "": "not a model extractor" is written, not implied.
    "baml_function": (True, _STR),
    "ingress_prefix": (False, _OPT_STR),
    "file_suffixes": (False, _STR_LIST),
    "identity_field": (False, _OPT_STR),
    "seeds_workflow": (False, _OPT_STR),
    "branch": (False, _STR),
    "refresh": (False, "a mapping or null"),
    # Vocabulary names, beyond the four every document has, that the kind's
    # asset supplies to its passes (today only ``elements``).
    "supplies": (False, _SUPPLY_LIST),
}

#: May be the empty string: "not a model extractor" is written as "".
_MAY_BE_EMPTY = ("extractor_config", "baml_function")

#: The extractor configs a kind file may name. None exists today: nothing in
#: this repo defines or reads one, so a new row leaves the field out (ruled
#: 2026-12-22: a row never names a config that does not exist; the five
#: rows that did were cleared the same day, architect ruling, option A).
EXTRACTOR_CONFIGS: frozenset[str] = frozenset()

REFRESH_KEYS: dict[str, bool] = {"url_template": True, "method": False, "auth": False}

#: A pass is written as its name, or as a mapping of these keys. ``uses`` is
#: the name. ``id`` is what the kind calls this use of the pass, and defaults
#: to the name. ``with`` sets the pass's declared parameters.
PASS_KEYS: dict[str, bool] = {"id": False, "uses": True, "with": False, "needs": False}

_PASS_ID = re.compile(r"[a-z][a-z0-9_]*")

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
    elif kind == _PASS_LIST:
        if not isinstance(value, list):
            raise KindFileError(file, key, "must be a list")
    elif kind == _SUPPLY_LIST:
        _check_supplies(file, value)
    else:  # refresh
        if value is not None and not isinstance(value, dict):
            raise KindFileError(file, key, "must be a mapping or null")


def _check_supplies(file: str, value: object) -> None:
    """``supplies`` is a list of the names in ``pass_names.SUPPLIED``, each once.

    The four names every document has are refused by name: a kind cannot
    "supply" what the document already is.
    """
    if not isinstance(value, list):
        raise KindFileError(file, "supplies", f"must be a list, not {value!r}")
    seen: list[str] = []
    for name in value:
        if name in pass_names.VOCABULARY:
            raise KindFileError(
                file, "supplies", f"{name!r} is one of the four names every document "
                                  f"has; only {list(pass_names.SUPPLIED)} can be supplied")
        if name not in pass_names.SUPPLIED:
            raise KindFileError(
                file, "supplies", f"{name!r} is not a name a kind can supply "
                                  f"(allowed: {list(pass_names.SUPPLIED)})")
        if name in seen:
            raise KindFileError(file, "supplies", f"{name!r} is listed twice")
        seen.append(name)


def _document_names(supplies: Iterable[str]) -> tuple[str, ...]:
    """The names a pass receives from the document for a kind with these
    ``supplies``: the four every document has, then what the kind supplies."""
    return tuple(pass_names.VOCABULARY) + tuple(supplies)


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


def model_pass_parameters(dotted: str) -> Optional[dict[str, object]]:
    """The parameters of a model pass's generated function, read with ``ast``.

    From the same text ``model_pass_exists`` reads, for the same reason: the
    client is not imported at load. Only the sync client's method counts (the
    stream and request classes repeat the names). ``self`` is left out and
    ``baml_options`` stays in, so a caller can refuse it. None if the class or
    the method cannot be found.
    """
    function = dotted.rpartition("::")[2]
    if not BAML_CLIENT.is_file():
        return None
    for node in ast.parse(_text(BAML_CLIENT)).body:
        if isinstance(node, ast.ClassDef) and node.name == "BamlSyncClient":
            for item in node.body:
                if isinstance(item, ast.FunctionDef) and item.name == function:
                    args = item.args
                    positional = args.posonlyargs + args.args
                    defaults = ([_NO_DEFAULT] * (len(positional) - len(args.defaults))
                                + list(args.defaults))
                    return {a.arg: d for a, d in zip(positional, defaults)
                            if a.arg != "self"}
    return None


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


_NO_DEFAULT = object()
_UNREADABLE = object()


def python_pass_parameters(dotted: str) -> Optional[dict[str, object]]:
    """The keyword parameters of a Python pass, each with its default.

    Read from the source with ``ast``, for the reason ``python_pass_exists``
    reads text. A default that is a plain literal is returned as its value;
    any other default as ``_UNREADABLE``; none as ``_NO_DEFAULT``. Returns None
    unless exactly one module defines the pass as a plain top-level function:
    a pass that is imported, assigned, a class or defined twice has no
    signature that can be read here, so its parameters cannot be set.
    """
    namespace, _, symbol = dotted.rpartition(".")
    found = []
    for _, path in pass_names.candidate_files(namespace):
        for node in ast.parse(_text(path)).body:
            if isinstance(node, ast.FunctionDef) and node.name == symbol:
                found.append(node)
    if len(found) != 1:
        return None
    args = found[0].args
    positional = args.posonlyargs + args.args
    defaults = [_NO_DEFAULT] * (len(positional) - len(args.defaults)) + list(args.defaults)
    pairs = list(zip(positional, defaults)) + [
        (arg, _NO_DEFAULT if default is None else default)
        for arg, default in zip(args.kwonlyargs, args.kw_defaults)]
    out: dict[str, object] = {}
    for arg, default in pairs:
        if default is _NO_DEFAULT:
            out[arg.arg] = _NO_DEFAULT
        elif isinstance(default, ast.Constant):
            out[arg.arg] = default.value
        else:
            out[arg.arg] = _UNREADABLE
    return out


def _is_literal(value: object) -> bool:
    """Text, a number, true or false, null, or a list or mapping of those."""
    if value is None or isinstance(value, (str, bool, int, float)):
        return True
    if isinstance(value, list):
        return all(_is_literal(v) for v in value)
    if isinstance(value, dict):
        return all(isinstance(k, str) and _is_literal(v) for k, v in value.items())
    return False


def _same_type(value: object, default: object) -> bool:
    """Whether a value may replace a literal default. A null or unreadable
    default says nothing about the type, so any literal is accepted there."""
    if default is None or default is _UNREADABLE or default is _NO_DEFAULT:
        return True
    if isinstance(default, bool) or isinstance(value, bool):
        return isinstance(default, bool) and isinstance(value, bool)
    if isinstance(default, float):
        return isinstance(value, (int, float))
    return type(value) is type(default)


def _check_with(file: str, uses: str, params: dict, unbuilt: frozenset[str],
                supplies: tuple[str, ...] = ()) -> None:
    where = f"passes: {uses}: with"
    if not params:
        return
    if _MODEL_PASS.match(uses):
        raise KindFileError(file, where, "a model pass takes no parameters yet")
    if uses in unbuilt:
        raise KindFileError(
            file, where, "the pass is unbuilt, so its parameters cannot be checked")
    signature = python_pass_parameters(uses)
    if signature is None:
        raise KindFileError(
            file, where, "the pass is not one plain function, so its "
                         "parameters cannot be read")
    for name, value in params.items():
        if not isinstance(name, str):
            raise KindFileError(file, where, f"{name!r} is not a parameter name")
        if name in _document_names(supplies):
            raise KindFileError(
                file, where, f"{name!r} comes from the document and cannot be set")
        word = pass_names.reserved_word(name)
        if word is not None:
            raise KindFileError(
                file, where, f"{name!r} is reserved ({word!r}); a kind file "
                             f"cannot set geometry, a tolerance or the evidence crop")
        if name not in signature:
            raise KindFileError(
                file, where, f"{name!r} is not a parameter of the pass "
                             f"(it has {sorted(n for n in signature if n not in _document_names(supplies))})")
        if not _is_literal(value):
            raise KindFileError(
                file, where, f"{name!r} must be text, a number, true, false, "
                             f"null, or a list or mapping of those")
        if not _same_type(value, signature[name]):
            raise KindFileError(
                file, where, f"{name!r} must be the same type as the pass's "
                             f"default ({type(signature[name]).__name__})")


def _check_needs(file: str, uses: str, needs: dict, params: dict,
                 earlier: list[str], unbuilt: frozenset[str],
                 supplies: tuple[str, ...] = ()) -> None:
    """``needs`` maps a parameter of the pass to the id of an EARLIER pass.

    Earlier, not merely other: the written order is the run order, so a need
    that points forward (or at the pass itself) could never be met, and a
    cycle cannot be written at all.
    """
    where = f"passes: {uses}: needs"
    if not needs:
        return
    if uses in unbuilt:
        raise KindFileError(
            file, where, "the pass is unbuilt, so its parameters cannot be checked")
    model_pass = bool(_MODEL_PASS.match(uses))
    signature = model_pass_parameters(uses) if model_pass else python_pass_parameters(uses)
    if signature is None:
        raise KindFileError(
            file, where, "the pass is not one plain function, so its "
                         "parameters cannot be read")
    for name, source in needs.items():
        if not isinstance(name, str):
            raise KindFileError(file, where, f"{name!r} is not a parameter name")
        if name in _document_names(supplies):
            raise KindFileError(
                file, where, f"{name!r} comes from the document, not from another pass")
        if model_pass and name == "baml_options":
            raise KindFileError(
                file, where, "baml_options belongs to the caller and cannot come "
                             "from another pass")
        if name not in signature:
            raise KindFileError(
                file, where, f"{name!r} is not a parameter of the pass "
                             f"(it has {sorted(n for n in signature if n not in _document_names(supplies))})")
        if name in params:
            raise KindFileError(
                file, where, f"{name!r} is set by with and cannot also come from a pass")
        if not isinstance(source, str) or source not in earlier:
            raise KindFileError(
                file, where, f"{name!r} needs {source!r}, which is not the id of "
                             f"an earlier pass (earlier: {earlier})")


def _pass_entries(file: str, value: list, unbuilt: frozenset[str],
                  supplies: tuple[str, ...] = ()) -> list[dict]:
    """Every pass of a kind as ``{id, uses, with, needs}``, checked, in written order."""
    entries: list[dict] = []
    for item in value:
        if isinstance(item, dict):
            for key in item:
                if key not in PASS_KEYS:
                    raise KindFileError(file, "passes", f"unknown key {key!r} in a pass")
            if "uses" not in item:
                raise KindFileError(file, "passes", "a pass written as a mapping needs uses")
            uses, ident, params = item["uses"], item.get("id", item["uses"]), item.get("with", {})
            needs = item.get("needs", {})
            if "id" in item and not (isinstance(ident, str) and _PASS_ID.fullmatch(ident)):
                raise KindFileError(
                    file, "passes", f"id {ident!r} must be lowercase letters, "
                                    f"digits and underscores, starting with a letter")
            if not isinstance(params, dict):
                raise KindFileError(file, "passes", "with must be a mapping")
            if not isinstance(needs, dict):
                raise KindFileError(file, "passes", "needs must be a mapping")
        else:
            uses, ident, params, needs = item, item, {}, {}
        if not _is_text(uses):
            raise KindFileError(
                file, "passes", "a pass must be its name, or a mapping with uses; "
                                "none blank or padded")
        _check_pass(file, uses, unbuilt)
        _check_with(file, uses, params, unbuilt, supplies)
        _check_needs(file, uses, needs, params, [e["id"] for e in entries], unbuilt,
                     supplies)
        entries.append({"id": ident, "uses": uses, "with": dict(params),
                        "needs": dict(needs)})
    for field, what in (("uses", "lists the same pass twice"),
                        ("id", "gives two passes the same id")):
        seen = [e[field] for e in entries]
        if len(set(seen)) != len(seen):
            raise KindFileError(file, "passes", what)
    return entries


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
    config = raw.get("extractor_config", "")
    if config and config not in EXTRACTOR_CONFIGS:
        raise KindFileError(
            file, "extractor_config",
            f"names {config!r}, which the loader cannot resolve; leave the key out")
    entries = _pass_entries(file, raw["passes"], frozenset(unbuilt),
                            tuple(raw.get("supplies", ())))
    _check_refresh(file, raw.get("refresh"))
    row = dict(raw)
    row["extractor_config"] = config
    # ``passes`` stays the list of names, which is what the published
    # registration carries. ``steps`` is the same list as written here, with
    # each pass's id and parameters; the dispatcher runs from it.
    row["passes"] = [e["uses"] for e in entries]
    row["steps"] = entries
    return row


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
