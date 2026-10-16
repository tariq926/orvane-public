"""Language packs: per-language phrasings of the intents in `orvane.reflex.catalog`.

A pack is a YAML or JSON document read with the strict loader in `orvane.common.documents`:

    language: en
    phrases:
      volume.set:
        - "set [the] volume to {level} [percent]"

Packs come from communities (blueprint Section 20), so they are untrusted: they can only phrase
intents defined in code, are bounded in size, and errors name the source and location, never
pack text. `Phrase` and `GrammarPack` enforce these rules when built, however they are built.
Control phrases (stop, cancel) must be plain words, so they can be checked for conflicts exactly
(see `orvane.reflex.matcher`).
"""

from __future__ import annotations

import json
import re
from collections.abc import Sequence
from dataclasses import dataclass
from importlib.resources import as_file, files
from importlib.resources.abc import Traversable
from pathlib import Path
from typing import Annotated, Final, final

from pydantic import BaseModel, ConfigDict, Field, JsonValue, StringConstraints, ValidationError

from orvane.common.documents import DocumentError, read_document
from orvane.reflex.catalog import CONTROL_KINDS, SIGNATURES, IntentKind
from orvane.reflex.errors import GrammarError
from orvane.reflex.grammar import MAX_TEMPLATE_CHARS, Template, parse_template
from orvane.reflex.normalize import Tokens

MAX_PACK_TEMPLATES: Final = 128
"""Most templates one pack may hold, across all intents."""

MAX_TEMPLATES_PER_INTENT: Final = 32
"""Most templates one pack may hold for one intent."""

BUILTIN_LANGUAGE: Final = "und"
"""The BCP 47 tag for "undetermined": the built-in control phrases belong to every language."""

_LANGUAGE: Final = re.compile(r"[a-z]{2,3}(-[a-z0-9]{2,8}){0,3}")
"""A plain BCP 47 language tag in lower case, such as `en`, `sw` or `pt-br`."""

_LANGUAGE_INPUT: Final = r"^[A-Za-z]{2,3}(-[A-Za-z0-9]{2,8}){0,3}$"
_PACK_SUFFIXES: Final = frozenset({".yaml", ".yml", ".json"})
_NAMEABLE_LOCATIONS: Final = frozenset({"language", "phrases", "[key]", *IntentKind})


@dataclass(frozen=True, slots=True)
class Phrase:
    """One template phrasing one intent.

    Its slots are the intent's, and control phrases are plain words (never longer than an
    utterance, since templates hold fewer elements than an utterance has words).
    """

    kind: IntentKind
    template: Template

    def __post_init__(self) -> None:
        """Refuse a template that does not fit its intent.

        Raises:
            GrammarError: If the template's slots differ from the intent's, or a control phrase
                is not plain words.
        """
        if dict(self.template.slots) != dict(SIGNATURES[self.kind]):
            raise GrammarError("the template's slots are not its intent's slots")
        if self.kind in CONTROL_KINDS and not self.template.is_plain:
            raise GrammarError("control phrases must be plain words")


@dataclass(frozen=True, slots=True)
class ControlPhrase:
    """A plain phrase for a control intent, as normalised words."""

    kind: IntentKind
    words: Tokens


@final
@dataclass(frozen=True, slots=True)
class GrammarPack:
    """A validated language pack. Build one with `parse_pack`, `load_pack` or `packs_in`."""

    language: str
    phrases: tuple[Phrase, ...]

    def __post_init__(self) -> None:
        """Refuse a pack with a non-canonical language tag or too many templates.

        Raises:
            GrammarError: If the language is not a lower-case BCP 47 tag, or the pack holds more
                than `MAX_PACK_TEMPLATES` phrases or `MAX_TEMPLATES_PER_INTENT` for one intent.
        """
        if not _LANGUAGE.fullmatch(self.language):
            raise GrammarError("pack languages must be lower-case BCP 47 tags")
        if len(self.phrases) > MAX_PACK_TEMPLATES:
            raise GrammarError(f"packs may hold at most {MAX_PACK_TEMPLATES} templates")
        for kind in IntentKind:
            if sum(phrase.kind is kind for phrase in self.phrases) > MAX_TEMPLATES_PER_INTENT:
                raise GrammarError(f"packs may hold at most {MAX_TEMPLATES_PER_INTENT} per intent")

    @property
    def controls(self) -> tuple[ControlPhrase, ...]:
        """The pack's control phrases, derived from its phrases."""
        return tuple(
            ControlPhrase(phrase.kind, phrase.template.words)
            for phrase in self.phrases
            if phrase.kind in CONTROL_KINDS
        )


BUILTIN_PACK: Final = GrammarPack(
    language=BUILTIN_LANGUAGE,
    phrases=(
        Phrase(IntentKind.STOP, parse_template("stop", SIGNATURES[IntentKind.STOP])),
        Phrase(IntentKind.CANCEL, parse_template("cancel", SIGNATURES[IntentKind.CANCEL])),
        Phrase(IntentKind.PANIC, parse_template("panic", SIGNATURES[IntentKind.PANIC])),
        Phrase(IntentKind.PANIC, parse_template("emergency stop", SIGNATURES[IntentKind.PANIC])),
    ),
)
"""The safety net: "stop", "cancel" and the panic phrases work in every language, with or
without packs."""

_TemplateText = Annotated[str, StringConstraints(min_length=1, max_length=MAX_TEMPLATE_CHARS)]
_IntentTemplates = Annotated[
    list[_TemplateText], Field(min_length=1, max_length=MAX_TEMPLATES_PER_INTENT)
]


class _PackDocument(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid", strict=True)

    language: Annotated[str, StringConstraints(pattern=_LANGUAGE_INPUT)]
    phrases: Annotated[dict[IntentKind, _IntentTemplates], Field(min_length=1)]


def parse_pack(document: JsonValue, *, source: str) -> GrammarPack:
    """Validate `document` as a language pack read from `source`.

    Language tags are case-insensitive and are stored in lower case.

    Raises:
        GrammarError: If the document is not a valid pack. Messages name `source` and the
            location, never pack text, and are not chained to the underlying error.
    """
    shape = _shape(document, source=source)
    total = sum(len(texts) for texts in shape.phrases.values())
    if total > MAX_PACK_TEMPLATES:
        raise GrammarError(f"{source}: packs may hold at most {MAX_PACK_TEMPLATES} templates")
    phrases = tuple(
        _phrase(kind, text, where=f"{source}: phrases.{kind}.{index}")
        for kind, texts in shape.phrases.items()
        for index, text in enumerate(texts)
    )
    return GrammarPack(shape.language.lower(), phrases)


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


def packs_in(directory: Traversable) -> tuple[GrammarPack, ...]:
    """Load every pack file (`.yaml`, `.yml`, `.json`) in `directory`, ordered by file name.

    Each pack's language must match its file name (`en.yaml` holds `language: en`).

    Blocking file I/O: async callers should run it in a worker thread.

    Raises:
        GrammarError: If a pack is invalid or its language does not match its file name.
    """
    packs: list[GrammarPack] = []
    for entry in sorted(directory.iterdir(), key=lambda entry: entry.name):
        suffix = Path(entry.name).suffix
        if suffix not in _PACK_SUFFIXES:
            continue
        with as_file(entry) as path:
            pack = load_pack(path)
        if pack.language != entry.name.removesuffix(suffix).lower():
            raise GrammarError(f"{entry.name}: the language does not match the file name")
        packs.append(pack)
    return tuple(packs)


def bundled_packs() -> tuple[GrammarPack, ...]:
    """Load the packs shipped with Orvane, from `orvane/reflex/intents/`.

    Raises:
        GrammarError: If a bundled pack is invalid.
    """
    return packs_in(files(__package__).joinpath("intents"))


def _shape(document: JsonValue, *, source: str) -> _PackDocument:
    try:
        text = json.dumps(document, allow_nan=False)
    except (TypeError, ValueError, RecursionError):
        problem = "(root): not a JSON document"
    else:
        try:
            return _PackDocument.model_validate_json(text, strict=True)
        except ValidationError as err:
            problem = "; ".join(
                f"{_location(error['loc'])}: {error['msg']}"
                for error in err.errors(
                    include_url=False, include_input=False, include_context=False
                )
            )
    raise GrammarError(f"{source}: {problem}")


def _phrase(kind: IntentKind, text: str, *, where: str) -> Phrase:
    try:
        return Phrase(kind, parse_template(text, SIGNATURES[kind]))
    except GrammarError as err:
        problem = str(err)
    raise GrammarError(f"{where}: {problem}")


def _location(loc: Sequence[int | str]) -> str:
    """Render a validation location, masking keys that are pack text rather than schema names."""
    parts = (
        str(part) if isinstance(part, int) or part in _NAMEABLE_LOCATIONS else "?" for part in loc
    )
    return ".".join(parts) or "(root)"
