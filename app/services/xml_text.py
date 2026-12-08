"""Text compatibility with XML 1.0."""
import re

_INVALID_XML_CHARACTERS = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\ud800-\udfff\ufffe\uffff]")


def strip_invalid_xml_chars(value: str) -> str:
    """Remove characters forbidden in XML 1.0 while preserving tabs and line breaks."""
    return _INVALID_XML_CHARACTERS.sub("", value)
