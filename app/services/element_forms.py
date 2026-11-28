"""HTML form data for sections and information blocks, validated with the questionnaire schema.

Field names: `heading_en`, `heading_de`, `description_en`, `description_de` for a
section; `text_en`, `text_de` for an information block.
"""

from dataclasses import dataclass
from dataclasses import field
from typing import Final
from typing import Optional
from typing import final

from starlette.datastructures import FormData

from app.schemas.questionnaire import InformationBlock
from app.schemas.questionnaire import Section
from app.schemas.questionnaire import new_id
from app.schemas.questionnaire import validate_element


def _text(data: FormData, name: str) -> str:
    value: Final[object] = data.get(name)
    return value if isinstance(value, str) else ""


def _pair(en: str, de: str) -> dict[str, str]:
    return {"en": en, "de": de}


@final
@dataclass
class SectionForm:
    """The fields of a section: an optional heading and description."""

    heading_en: str = ""
    heading_de: str = ""
    description_en: str = ""
    description_de: str = ""
    errors: list[str] = field(default_factory=list[str])

    @classmethod
    def from_section(cls, section: Section) -> "SectionForm":
        return cls(
            heading_en=section.heading.en or "" if section.heading else "",
            heading_de=section.heading.de or "" if section.heading else "",
            description_en=section.description.en or "" if section.description else "",
            description_de=section.description.de or "" if section.description else "",
        )

    @classmethod
    def from_form(cls, data: FormData) -> "SectionForm":
        return cls(
            heading_en=_text(data, "heading_en"),
            heading_de=_text(data, "heading_de"),
            description_en=_text(data, "description_en"),
            description_de=_text(data, "description_de"),
        )

    def validate(self) -> Optional[Section]:
        """Return the section, or `None` after filling `errors`."""
        self.errors.clear()
        config: Final[dict[str, object]] = {"type": "section", "id": new_id()}
        if self.heading_en.strip() or self.heading_de.strip():
            config["heading"] = _pair(self.heading_en, self.heading_de)
        if self.description_en.strip() or self.description_de.strip():
            config["description"] = _pair(self.description_en, self.description_de)
        result: Final = validate_element(config)
        if isinstance(result, list):
            self.errors.extend(dict.fromkeys(issue.message for issue in result))
            return None
        if not isinstance(result, Section):  # pragma: no cover - the type tag is fixed
            raise AssertionError
        return result


@final
@dataclass
class InformationForm:
    """The text of an information block."""

    text_en: str = ""
    text_de: str = ""
    errors: list[str] = field(default_factory=list[str])

    @classmethod
    def from_block(cls, block: InformationBlock) -> "InformationForm":
        return cls(text_en=block.text.en or "", text_de=block.text.de or "")

    @classmethod
    def from_form(cls, data: FormData) -> "InformationForm":
        return cls(text_en=_text(data, "text_en"), text_de=_text(data, "text_de"))

    def validate(self) -> Optional[InformationBlock]:
        """Return the block, or `None` after filling `errors`."""
        self.errors.clear()
        result: Final = validate_element({
            "type": "information",
            "id": new_id(),
            "text": _pair(self.text_en, self.text_de),
        })
        if isinstance(result, list):
            self.errors.extend(dict.fromkeys(issue.message for issue in result))
            return None
        if not isinstance(result, InformationBlock):  # pragma: no cover - the type tag is fixed
            raise AssertionError
        return result
