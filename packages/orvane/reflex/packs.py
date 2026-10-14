"""Language packs: per-language phrasings of the intents in `orvane.reflex.catalog`.

A pack is a YAML or JSON document read with the strict loader in `orvane.common.documents`:

    language: en
    phrases:
      volume.set:
        - "set [the] volume to {level} [percent]"

Packs come from communities (blueprint Section 20), so they are untrusted: they can only phrase
intents defined in code, are bounded in size, and errors name the source and location, never
pack text. Control phrases (stop, cancel) must be plain words, so they can be checked for
conflicts exactly (see `orvane.reflex.matcher`).
"""

from __future__ import annotations

import json
from collections.abc import Sequence
from dataclasses import dataclass
from importlib.resources import as_file, files
from pathlib import Path
from typing import Annotated, Final, final

from pydantic import BaseModel, ConfigDict, Field, JsonValue, StringConstraints, ValidationError

from orvane.common.documents import DocumentError, read_document
from orvane.reflex.catalog import CONTROL_KINDS, SIGNATURES, IntentKind
from orvane.reflex.errors import GrammarError
from orvane.reflex.grammar import MAX_TEMPLATE_CHARS, Template, parse_template
from orvane.reflex.normalize import Tokens, tokenize

MAX_PACK_TEMPLATES: Final = 128
"""Most templates one pack may hold, across all intents."""

MAX_TEMPLATES_PER_INTENT: Final = 32
"""Most templates one pack may hold for one intent."""

BUILTIN_LANGUAGE: Final = "und"
"""The BCP 47 tag for "undetermined": the built-in control phrases belong to every language."""

LANGUAGE_PATTERN: Final = r"^[a-z]{2,3}(-[A-Za-z0-9]{2,8}){0,3}$"
"""A plain BCP 47 language tag such as `en`, `sw` or `pt-BR`."""

_PACK_SUFFIXES: Final = frozenset({".yaml", ".yml", ".json"})
_NAMEABLE_LOCATIONS: Final = frozenset({"language", "phrases", "[key]", *IntentKind})


@dataclass(frozen=True, slots=True)
class Phrase:
    """One template phrasing one intent."""

    kind: IntentKind
    template: Template


@dataclass(frozen=True, slots=True)
class ControlPhrase:
    """A plain phrase for a control intent, as normalised words."""

    kind: IntentKind
    words: Tokens


@final
@dataclass(frozen=True, slots=True)
class GrammarPack:
    """A validated language pack. Build one with `parse_pack`, `load_pack` or `bundled_packs`."""

    language: str
    phrases: tuple[Phrase, ...]
    controls: tuple[ControlPhrase, ...]


BUILTIN_PACK: Final = GrammarPack(
    language=BUILTIN_LANGUAGE,
    phrases=(
        Phrase(IntentKind.STOP, parse_template("stop", SIGNATURES[IntentKind.STOP])),
        Phrase(IntentKind.CANCEL, parse_template("cancel", SIGNATURES[IntentKind.CANCEL])),
    ),
    controls=(
        ControlPhrase(IntentKind.STOP, ("stop",)),
        ControlPhrase(IntentKind.CANCEL, ("cancel",)),
    ),
)
"""The safety net: "stop" and "cancel" work in every language, with or without packs."""

_TemplateText = Annotated[str, StringConstraints(min_length=1, max_length=MAX_TEMPLATE_CHARS)]


class _PackDocument(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid", strict=True)

    language: Annotated[str, StringConstraints(pattern=LANGUAGE_PATTERN)]
    phrases: Annotated[
        dict[
            IntentKind,
            Annotated[
                list[_TemplateText], Field(min_length=1, max_length=MAX_TEMPLATES_PER_INTENT)
            ],
        ],
        Field(min_length=1),
    ]


def parse_pack(document: JsonValue, *, source: str) -> GrammarPack:
    """Validate `document` as a language pack read from `source`.

    Raises:
        GrammarError: If the document is not a valid pack. Messages name `source` and the
            location, never pack text.
    """
    shape = _shape(document, source=source)
    total = sum(len(texts) for texts in shape.phrases.values())
    if total > MAX_PACK_TEMPLATES:
        raise GrammarError(f"{source}: packs may hold at most {MAX_PACK_TEMPLATES} templates")
    phrases: list[Phrase] = []
    controls: list[ControlPhrase] = []
    for kind, texts in shape.phrases.items():
        for index, text in enumerate(texts):
            template = _template(kind, text, where=f"{source}: phrases.{kind}.{index}")
            phrases.append(Phrase(kind, template))
            if kind in CONTROL_KINDS:
                controls.append(ControlPhrase(kind, tokenize(text)))
    return GrammarPack(shape.language, tuple(phrases), tuple(controls))


def load_pack(path: Path) -> GrammarPack:
    """Strictly read and validate the language pack at `path`.

    Blocking file I/O: async callers should run it in a worker thread.

    Raises:
        GrammarError: If the file is unreadable or not a valid pack.
    """
    try:
        document = read_document(path)
    except DocumentError as err:
        unreadable = str(err)
    else:
        return parse_pack(document, source=path.name)
    raise GrammarError(unreadable)


def bundled_packs() -> tuple[GrammarPack, ...]:
    """Load the packs shipped with Orvane, ordered by file name.

    Each pack's language must match its file name (`en.yaml` holds `language: en`).

    Raises:
        GrammarError: If a bundled pack is invalid.
    """
    packs: list[GrammarPack] = []
    entries = sorted(files(__package__).joinpath("intents").iterdir(), key=lambda e: e.name)
    for entry in entries:
        suffix = Path(entry.name).suffix
        if suffix not in _PACK_SUFFIXES:
            continue
        with as_file(entry) as path:
            pack = load_pack(path)
        if pack.language != entry.name.removesuffix(suffix):
            raise GrammarError(f"{entry.name}: the language does not match the file name")
        packs.append(pack)
    return tuple(packs)


def _shape(document: JsonValue, *, source: str) -> _PackDocument:
    try:
        return _PackDocument.model_validate_json(json.dumps(document), strict=True)
    except ValidationError as err:
        problems = "; ".join(
            f"{_location(error['loc'])}: {error['msg']}"
            for error in err.errors(include_url=False, include_input=False, include_context=False)
        )
    raise GrammarError(f"{source}: {problems}")


def _template(kind: IntentKind, text: str, *, where: str) -> Template:
    try:
        template = parse_template(text, SIGNATURES[kind])
    except GrammarError as err:
        problem = str(err)
    else:
        if kind not in CONTROL_KINDS or template.is_plain:
            return template
        problem = "control phrases must be plain words"
    raise GrammarError(f"{where}: {problem}")


def _location(loc: Sequence[int | str]) -> str:
    """Render a validation location, masking keys that are pack text rather than schema names."""
    parts = (
        str(part) if isinstance(part, int) or part in _NAMEABLE_LOCATIONS else "?" for part in loc
    )
    return ".".join(parts) or "(root)"
