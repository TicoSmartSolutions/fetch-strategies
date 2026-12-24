"""Safe XML reading for the providers that answer in XML.

The body comes from a third party, so it is parsed with ``defusedxml`` with DTDs, entities and
external references forbidden. That closes XXE, entity expansion ("billion laughs") and external
fetches.
"""

from xml.etree import ElementTree  # Only for the element type and for building our own requests.

from defusedxml import DefusedXmlException
from defusedxml import ElementTree as SafeElementTree


class MalformedXmlError(ValueError):
    """The text is not well-formed XML, or uses a forbidden construct (DTD, entity, external)."""


def parse_xml(text: str, *, expected_root: str) -> ElementTree.Element:
    """Parses XML text safely and checks the root element.

    Args:
        text: XML document.
        expected_root: Required name of the root element.

    Returns:
        The root element.

    Raises:
        MalformedXmlError: If the text is not valid XML, uses a DTD or entity, or has another
            root element.
    """

    try:
        root = SafeElementTree.fromstring(text, forbid_dtd=True)
    except (ElementTree.ParseError, DefusedXmlException) as error:
        raise MalformedXmlError("The XML is malformed or uses a forbidden construct.") from error

    if root.tag != expected_root:
        raise MalformedXmlError(f"The XML root must be <{expected_root}>.")

    return root


def child_text(element: ElementTree.Element, tag: str) -> str | None:
    """Returns the stripped text of the child ``tag``, or ``None`` if absent or empty."""

    text = element.findtext(tag)
    if text is None:
        return None

    return text.strip() or None
