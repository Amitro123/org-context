"""A strict YAML subset for wiki page frontmatter.

Supported: block mappings, block sequences (including sequences of mappings), flow lists of
scalars (``[a, "b", 3]``), plain / single-quoted / double-quoted scalars, integers and ``#``
comments. Everything else (anchors, aliases, tags, multi-line strings, flow mappings, tabs) is
rejected with a line number, so an agent gets a precise error instead of a silent misparse.
"""

import re
from typing import Any

_KEY = re.compile(r"^([A-Za-z_][A-Za-z0-9_-]*):(?:[ ]+(.*))?$")
_INT = re.compile(r"^-?[0-9]{1,9}$")
_FORBIDDEN_START = tuple("{&*!|>%@`")
_ESCAPES = {'"': '"', "\\": "\\", "n": "\n", "t": "\t", "/": "/"}


class YamlSubsetError(ValueError):
    def __init__(self, line, message):
        super().__init__(f"line {line}: {message}")
        self.line = line
        self.detail = message


def _opens_quote(text, i):
    """A quote opens a quoted scalar only at the start of a value, as in YAML; "it's" is plain."""
    before = text[:i].rstrip(" ")
    return not before or before[-1] in ",["


def _strip_comment(text, line):
    """Drop a trailing ' #' comment that is outside quotes."""
    quote = None
    i = 0
    while i < len(text):
        ch = text[i]
        if quote == '"' and ch == "\\":
            i += 2
            continue
        if quote:
            if ch == quote:
                quote = None
        elif ch in "\"'" and _opens_quote(text, i):
            quote = ch
        elif ch == "#" and (i == 0 or text[i - 1] in " \t"):
            return text[:i].rstrip()
        i += 1
    if quote:
        raise YamlSubsetError(line, "unterminated quoted string")
    return text.rstrip()


def _double_quoted(body, line):
    out = []
    i = 0
    while i < len(body):
        ch = body[i]
        if ch == "\\":
            if i + 1 >= len(body) or body[i + 1] not in _ESCAPES:
                raise YamlSubsetError(
                    line, "unsupported escape in double-quoted string"
                )
            out.append(_ESCAPES[body[i + 1]])
            i += 2
            continue
        if ch == '"':
            raise YamlSubsetError(line, "unexpected quote inside string")
        out.append(ch)
        i += 1
    return "".join(out)


def _scalar(text, line, *, in_flow=False):
    text = text.strip()
    if not text:
        raise YamlSubsetError(line, "empty value")
    if text[0] == '"':
        if len(text) < 2 or text[-1] != '"':
            raise YamlSubsetError(line, "unterminated double-quoted string")
        return _double_quoted(text[1:-1], line)
    if text[0] == "'":
        if len(text) < 2 or text[-1] != "'":
            raise YamlSubsetError(line, "unterminated single-quoted string")
        inner = text[1:-1]
        if "'" in inner.replace("''", ""):
            raise YamlSubsetError(line, "unescaped quote in single-quoted string")
        return inner.replace("''", "'")
    if text.startswith(_FORBIDDEN_START) or (text[0] == "[" and in_flow):
        raise YamlSubsetError(
            line,
            "unsupported YAML construct ("
            + text[0]
            + "); to use it as text, wrap the whole value in double quotes",
        )
    if in_flow and ("]" in text or "[" in text):
        raise YamlSubsetError(line, "nested flow collections are not supported")
    if _INT.fullmatch(text):
        return int(text)
    if ": " in text or text.endswith(":"):
        raise YamlSubsetError(line, "plain value contains ': '; quote it")
    return text


def _split_flow(body, line):
    items = []
    current = []
    quote = None
    i = 0
    while i < len(body):
        ch = body[i]
        if quote == '"' and ch == "\\" and i + 1 < len(body):
            current.append(body[i : i + 2])
            i += 2
            continue
        if quote:
            if ch == quote:
                quote = None
        elif ch in "\"'" and _opens_quote(body, i):
            quote = ch
        elif ch == ",":
            items.append("".join(current))
            current = []
            i += 1
            continue
        current.append(ch)
        i += 1
    tail = "".join(current)
    if tail.strip() or items:
        items.append(tail)
    return [_scalar(x, line, in_flow=True) for x in items]


def _value(text, line):
    text = _strip_comment(text, line)
    if text.startswith("["):
        if not text.endswith("]"):
            raise YamlSubsetError(line, "unterminated flow list")
        return _split_flow(text[1:-1], line)
    return _scalar(text, line)


def _tokenize(text, first_line):
    lines = []
    for offset, raw in enumerate(text.split("\n")):
        number = first_line + offset
        if "\t" in raw[: len(raw) - len(raw.lstrip(" \t"))]:
            raise YamlSubsetError(number, "tabs are not allowed for indentation")
        stripped = raw.strip()
        if not stripped or stripped.startswith("#"):
            continue
        indent = len(raw) - len(raw.lstrip(" "))
        lines.append([number, indent, raw[indent:].rstrip()])
    return lines


def _is_item(content):
    return content == "-" or content.startswith("- ")


class _Parser:
    def __init__(self, lines):
        self.lines = lines
        self.i = 0

    def node(self, indent):
        if _is_item(self.lines[self.i][2]):
            return self.sequence(indent)
        return self.mapping(indent)

    def child(self, parent_indent, number):
        """The block value of a 'key:' or '-' line with nothing after it."""
        if self.i >= len(self.lines):
            raise YamlSubsetError(number, "missing value")
        _, indent, content = self.lines[self.i]
        if indent > parent_indent or (indent == parent_indent and _is_item(content)):
            return self.node(indent)
        raise YamlSubsetError(number, "missing value")

    def mapping(self, indent):
        result = {}
        while self.i < len(self.lines):
            number, current, content = self.lines[self.i]
            if current < indent or (current == indent and _is_item(content)):
                break
            if current > indent:
                raise YamlSubsetError(number, "unexpected indentation")
            match = _KEY.fullmatch(content)
            if not match:
                raise YamlSubsetError(number, "expected 'key: value'")
            key, rest = match.group(1), match.group(2)
            if key in result:
                raise YamlSubsetError(number, "duplicate key '" + key + "'")
            self.i += 1
            rest = _strip_comment(rest, number) if rest is not None else ""
            result[key] = (
                self.child(indent, number) if not rest else _value(rest, number)
            )
        return result

    def sequence(self, indent):
        result = []
        while self.i < len(self.lines):
            number, current, content = self.lines[self.i]
            if current < indent:
                break
            if current > indent:
                raise YamlSubsetError(number, "unexpected indentation")
            if not _is_item(content):
                break
            rest = content[1:].lstrip(" ")
            if not rest:
                self.i += 1
                result.append(self.child(indent, number))
            elif _KEY.fullmatch(_strip_comment(rest, number)):
                # '- key: value' opens a mapping whose keys align with 'key'.
                column = current + len(content) - len(rest)
                self.lines[self.i] = [number, column, rest]
                result.append(self.mapping(column))
            else:
                self.i += 1
                result.append(_value(rest, number))
        return result


def parse(text, first_line=1):
    """Parse a frontmatter block into a dict; raise YamlSubsetError on anything unsupported."""
    lines = _tokenize(text, first_line)
    if not lines:
        return {}
    if lines[0][1] != 0 or _is_item(lines[0][2]):
        raise YamlSubsetError(lines[0][0], "frontmatter must be a top-level mapping")
    parser = _Parser(lines)
    value = parser.mapping(0)
    if parser.i != len(lines):
        raise YamlSubsetError(lines[parser.i][0], "unexpected content")
    return value


# --- Canonical writer: what 'wiki fix' uses to rewrite frontmatter. parse(dump(x)) == x. ---

_PLAIN_FORBIDDEN = re.compile(
    r"(^[\s\-?#'\"\[\]{}&*!|>%@`,])|(: )|( #)|(:$)|(\s$)|[\n\t]"
)
_INT_LIKE = re.compile(r"^-?[0-9]+$")


def _plain_ok(text, *, in_flow):
    if not text or _PLAIN_FORBIDDEN.search(text) or _INT_LIKE.fullmatch(text):
        return False
    return not (in_flow and any(c in text for c in ",[]"))


def _quote(text):
    escaped = (
        text.replace("\\", "\\\\")
        .replace('"', '\\"')
        .replace("\n", "\\n")
        .replace("\t", "\\t")
    )
    return '"' + escaped + '"'


def _scalar_out(value, *, in_flow=False):
    if isinstance(value, bool) or not isinstance(value, (int, str)):
        raise TypeError("only strings, integers, lists and mappings can be written")
    if isinstance(value, int):
        return str(value)
    return value if _plain_ok(value, in_flow=in_flow) else _quote(value)


def _is_scalar_list(value):
    return isinstance(value, list) and all(
        not isinstance(v, (list, dict)) for v in value
    )


def _mapping_out(mapping, indent, out, first_prefix=None):
    pad = " " * indent
    for n, (key, value) in enumerate(mapping.items()):
        lead = first_prefix if (n == 0 and first_prefix is not None) else pad
        if isinstance(value, dict):
            out.append(f"{lead}{key}:")
            _mapping_out(value, indent + 2, out)
        elif _is_scalar_list(value):
            items = ", ".join(_scalar_out(v, in_flow=True) for v in value)
            out.append(f"{lead}{key}: [{items}]")
        elif isinstance(value, list):
            out.append(f"{lead}{key}:")
            for item in value:
                child = " " * (indent + 2)
                if isinstance(item, dict) and item:
                    _mapping_out(item, indent + 4, out, first_prefix=child + "- ")
                elif isinstance(item, list):
                    raise TypeError("nested lists are not supported")
                else:
                    out.append(f"{child}- {_scalar_out(item)}")
        else:
            out.append(f"{lead}{key}: {_scalar_out(value)}")


def dump(mapping):
    """Write a mapping in the subset parse() reads: block style, flow lists of scalars."""
    out: list[Any] = []
    _mapping_out(mapping, 0, out)
    return "\n".join(out) + "\n"
