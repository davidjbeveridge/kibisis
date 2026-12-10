"""Bounded, surgical YAML support for an explicitly selected Hermes config.

This is deliberately not a general YAML implementation. Only mcp_servers is
interpreted; unrelated top-level sections remain opaque bytes. Native values are
returned to the caller for hashing, but are never included in error messages.
"""
import json
import math
import re

from .core import RegistryError

__all__ = ('parse_servers', 'add_server')

_MAX_BYTES = 1_000_000
_MAX_DEPTH = 32
_MAX_ITEMS = 1_000
_MAX_NODES = 10_000
_MAX_SCALAR = 16_384
_EMPTY = object()
_NAME = 'capability_registry'
_INT = re.compile(r'[-+]?[0-9]+\Z')
_FLOAT = re.compile(
    r'[-+]?(?:(?:[0-9]+\.[0-9]*|\.[0-9]+)(?:[eE][-+]?[0-9]+)?|'
    r'[0-9]+[eE][-+]?[0-9]+)\Z')
_DOCUMENT = re.compile(r'(?:---|\.\.\.)(?:[ \t]+|\Z)')


def _error(message='unsupported or malformed Hermes YAML', suppress=False):
    if suppress:
        raise RegistryError(message) from None
    raise RegistryError(message)


class _Line:
    __slots__ = ('start', 'end', 'text', 'indent', 'content')

    def __init__(self, start, end, text):
        self.start = start
        self.end = end
        self.text = text
        prefix = re.match(r'[ \t]*', text).group()
        if '\t' in prefix:
            _error('tabs in Hermes YAML indentation are unsupported')
        self.indent = len(prefix)
        self.content = text[self.indent:]


def _significant(line):
    return bool(line.content.strip(' \t')) and not line.content.startswith('#')


def _plain_comment(value):
    for index, char in enumerate(value):
        if char == '#' and (index == 0 or value[index - 1] in ' \t'):
            return value[:index]
    return value


def _suffix(value, end):
    suffix = value[end:]
    if not suffix:
        return
    if suffix[0] not in ' \t':
        _error()
    suffix = suffix.lstrip(' \t')
    if suffix and not suffix.startswith('#'):
        _error()


def _quoted(value, token=False):
    if len(value) > _MAX_SCALAR:
        _error('Hermes YAML scalar exceeds bounded scope')
    if value.startswith('"'):
        try:
            result, end = json.JSONDecoder().raw_decode(value)
        except (ValueError, UnicodeError):
            _error(suppress=True)
        if not isinstance(result, str):
            _error()
        if not token:
            _suffix(value, end)
    else:
        result = []
        index = 1
        while index < len(value):
            char = value[index]
            if char == "'":
                if index + 1 < len(value) and value[index + 1] == "'":
                    result.append("'")
                    index += 2
                    continue
                end = index + 1
                if not token:
                    _suffix(value, end)
                break
            result.append(char)
            index += 1
        else:
            _error()
        result = ''.join(result)
    if (len(result) > _MAX_SCALAR or '\x00' in result or
            any(0xD800 <= ord(char) <= 0xDFFF for char in result)):
        _error('invalid Hermes YAML scalar')
    return result, end


def _pair(content):
    """Return key, inline text and its offset, or None for a plain scalar."""
    if not content:
        _error()
    if content[0] in "'\"":
        key, end = _quoted(content, token=True)
        # A quoted key's suffix is the mapping colon, not a scalar comment.
        rest = content[end:]
        match = re.match(r'[ \t]*:', rest)
        if not match:
            return None
        colon = end + match.end() - 1
    else:
        colon = None
        for index, char in enumerate(content):
            if char == '#' and (index == 0 or content[index - 1] in ' \t'):
                break
            if char == ':' and (index + 1 == len(content) or content[index + 1] in ' \t'):
                colon = index
                break
        if colon is None:
            return None
        key = content[:colon].rstrip(' \t')
        if (not key or key[0] in '&*!|>{}[],%@`' or
                re.match(r'[-?:](?:[ \t]|\Z)', key)):
            _error()
    if colon + 1 < len(content) and content[colon + 1] not in ' \t':
        _error()
    if not isinstance(key, str) or not key or len(key) > _MAX_SCALAR:
        _error('invalid Hermes YAML mapping key')
    if key == '<<':
        _error('Hermes YAML merge keys are unsupported')
    return key, content[colon + 1:], colon + 1


def _inline(value):
    value = value.lstrip(' \t')
    if not value or value.startswith('#'):
        return _EMPTY
    if value[0] in "'\"":
        return _quoted(value)[0]
    plain = _plain_comment(value).rstrip(' \t')
    if not plain:
        return _EMPTY
    if len(plain) > _MAX_SCALAR:
        _error('Hermes YAML scalar exceeds bounded scope')
    if plain[0] in '&*!|>':
        _error()
    if plain[0] in '{[':
        if re.fullmatch(r'\{[ \t]*\}', plain):
            return {}
        if re.fullmatch(r'\[[ \t]*\]', plain):
            return []
        _error('non-empty Hermes YAML flow collections are unsupported')
    if plain[0] in '%@`':
        _error()
    if re.match(r'-(?:[ \t]|\Z)', plain):
        _error('nested Hermes YAML sequence indicators are unsupported')
    if re.search(r':(?:[ \t]|\Z)', plain):
        _error()
    if any(ord(char) < 32 and char != '\t' for char in plain):
        _error('invalid Hermes YAML scalar')
    if plain.lower() in ('.inf', '+.inf', '-.inf', '.nan'):
        _error('non-JSON Hermes YAML number refused')
    if plain.lower() in ('y', 'n', 'yes', 'no', 'on', 'off'):
        _error('ambiguous YAML 1.1 boolean scalar refused')
    if plain in ('~', 'null', 'Null', 'NULL'):
        return None
    if plain in ('true', 'True', 'TRUE'):
        return True
    if plain in ('false', 'False', 'FALSE'):
        return False
    if _INT.fullmatch(plain):
        if len(plain) > 100:
            _error('Hermes YAML number exceeds bounded scope')
        try:
            return int(plain)
        except ValueError:
            _error(suppress=True)
    if _FLOAT.fullmatch(plain):
        try:
            number = float(plain)
        except ValueError:
            _error(suppress=True)
        if not math.isfinite(number):
            _error('non-JSON Hermes YAML number refused')
        return number
    return plain


def _opaque_inline(value):
    """Reject line-breaking quote/flow constructs without interpreting content."""
    value = value.lstrip(' \t')
    if not value or value.startswith('#'):
        return
    if value[0] in "'\"":
        _quoted(value)
        return
    if value[0] in '&*!':
        _error('anchors, aliases and tags in top-level Hermes YAML are unsupported')
    if value[0] not in '[{':
        return
    stack = []
    quote = None
    escaped = False
    index = 0
    while index < len(value):
        char = value[index]
        if quote == '"':
            if escaped:
                escaped = False
            elif char == '\\':
                escaped = True
            elif char == '"':
                quote = None
        elif quote == "'":
            if char == "'":
                if index + 1 < len(value) and value[index + 1] == "'":
                    index += 1
                else:
                    quote = None
        elif char == '#' and (index == 0 or value[index - 1] in ' \t'):
            break
        elif char in "'\"":
            quote = char
        elif char in '[{':
            stack.append(char)
        elif char in ']}':
            expected = '{' if char == '}' else '['
            if not stack or stack.pop() != expected:
                _error('malformed top-level Hermes YAML flow value')
            if not stack:
                _suffix(value, index + 1)
                return
        index += 1
    _error('unterminated top-level Hermes YAML quote or flow value')


def _dash(content):
    return content == '-' or (content.startswith('-') and len(content) > 1 and content[1] in ' \t')


class _Parser:
    def __init__(self, lines):
        self.lines = lines
        self.nodes = 0

    def _count(self):
        self.nodes += 1
        if self.nodes > _MAX_NODES:
            _error('Hermes YAML exceeds bounded node scope')

    def _next(self, index, end):
        while index < end and not _significant(self.lines[index]):
            index += 1
        return index

    def _block(self, index, indent, depth, end):
        if depth > _MAX_DEPTH:
            _error('Hermes YAML exceeds bounded nesting depth')
        if _dash(self.lines[index].content):
            return self._sequence(index, indent, depth, end)
        return self._mapping(index, indent, depth, end)

    def _value(self, inline, index, indent, depth, end, allow_indentless=True):
        value = _inline(inline)
        if value is not _EMPTY:
            self._count()
            return value, index + 1
        following = self._next(index + 1, end)
        if following < end:
            line = self.lines[following]
            if line.indent > indent:
                return self._block(following, line.indent, depth, end)
            if allow_indentless and line.indent == indent and _dash(line.content):
                # PyYAML commonly emits indentless sequences as mapping values.
                return self._sequence(following, indent, depth, end)
        self._count()
        return None, index + 1

    def _mapping(self, index, indent, depth, end, first_content=None):
        if depth > _MAX_DEPTH:
            _error('Hermes YAML exceeds bounded nesting depth')
        result = {}
        first = first_content is not None
        while True:
            index = self._next(index, end)
            if index >= end:
                break
            line = self.lines[index]
            if not first:
                if line.indent < indent:
                    break
                if line.indent > indent:
                    _error('invalid Hermes YAML indentation')
                if _dash(line.content):
                    break
                content = line.content
            else:
                content = first_content
            found = _pair(content)
            if found is None:
                _error('Hermes YAML mapping entry required')
            key, inline, _ = found
            if key in result:
                _error('duplicate Hermes YAML mapping keys refused')
            value, following = self._value(inline, index, indent, depth + 1, end)
            result[key] = value
            self._count()
            if len(result) > _MAX_ITEMS:
                _error('Hermes YAML mapping exceeds bounded item scope')
            index = following
            first = False
        return result, index

    def _sequence(self, index, indent, depth, end):
        if depth > _MAX_DEPTH:
            _error('Hermes YAML exceeds bounded nesting depth')
        result = []
        while True:
            index = self._next(index, end)
            if index >= end:
                break
            line = self.lines[index]
            if line.indent != indent or not _dash(line.content):
                break
            inline = line.content[1:]
            prefix = re.match(r'[ \t]*', inline).group()
            if '\t' in prefix:
                _error('tabs in Hermes YAML sequence alignment are unsupported')
            stripped = inline[len(prefix):]
            if _dash(stripped):
                _error('nested Hermes YAML sequence indicators are unsupported')
            found = _pair(stripped) if stripped and not stripped.startswith('#') else None
            if found is not None:
                if len(prefix) != 1:
                    _error('compact Hermes YAML sequence mappings require exact alignment')
                # One dash and one space determine continuation indentation.
                value, following = self._mapping(
                    index, indent + 2, depth + 1, end, first_content=stripped)
            else:
                value, following = self._value(
                    inline, index, indent, depth + 1, end, allow_indentless=False)
            result.append(value)
            self._count()
            if len(result) > _MAX_ITEMS:
                _error('Hermes YAML sequence exceeds bounded item scope')
            index = following
        return result, index


def _duplicates(items):
    result = {}
    for key, value in items:
        if key in result:
            _error('duplicate Hermes YAML mapping keys refused')
        result[key] = value
    return result


def _validate_facade(entry):
    if (not isinstance(entry, dict) or not {'command', 'args'} <= set(entry) or
            set(entry) - {'command', 'args', 'env'} or
            not isinstance(entry.get('command'), str) or not entry['command'] or
            not isinstance(entry.get('args'), list) or
            any(not isinstance(value, str) for value in entry['args'])):
        _error('bounded Hermes stdio facade entry required')
    env = entry.get('env')
    if env is not None and (not isinstance(env, dict) or
            any(not isinstance(key, str) or not key or not isinstance(value, str)
                for key, value in env.items())):
        _error('bounded Hermes stdio facade entry required')
    values = [entry['command'], *entry['args']]
    if env:
        values.extend(env)
        values.extend(env.values())
    if (len(entry['args']) > _MAX_ITEMS or env is not None and len(env) > _MAX_ITEMS or
            any(len(value) > _MAX_SCALAR for value in values) or
            any(any(ord(char) < 32 or 0xD800 <= ord(char) <= 0xDFFF or
                    char in '\u0085\u2028\u2029' for char in value)
                for value in values)):
        _error('bounded Hermes stdio facade entry required')
    return entry


def _generated_flow(inline):
    """Read only the deterministic flow shape emitted for an empty mcp_servers."""
    value = inline.lstrip(' \t')
    try:
        data, end = json.JSONDecoder(object_pairs_hook=_duplicates).raw_decode(value)
        _suffix(value, end)
    except RegistryError:
        raise
    except (ValueError, UnicodeError):
        _error('non-empty Hermes YAML flow collections are unsupported', suppress=True)
    if not isinstance(data, dict) or set(data) != {_NAME}:
        _error('non-empty Hermes YAML flow collections are unsupported')
    facade = _validate_facade(data[_NAME])
    plain = value[:end]
    expected = json.dumps(_NAME) + ':' + json.dumps(
        _ordered_entry(facade), ensure_ascii=False, separators=(',', ':'))
    if plain[1:-1].strip(' \t') != expected:
        _error('non-empty Hermes YAML flow collections are unsupported')
    return data


def _document(raw):
    if len(raw) > _MAX_BYTES:
        _error('Hermes config exceeds bounded scope')
    if raw.startswith(b'\xef\xbb\xbf'):
        _error('UTF-8 BOM in Hermes config is unsupported')
    if b'\x00' in raw:
        _error('Hermes config must be strict NUL-free UTF-8')
    try:
        text = raw.decode('utf-8')
    except UnicodeError:
        _error('Hermes config must be strict NUL-free UTF-8', suppress=True)
    if any(char in text for char in ('\u0085', '\u2028', '\u2029')):
        _error()
    crlf = text.count('\r\n')
    lf = text.count('\n') - crlf
    if crlf and lf or re.search(r'\r(?!\n)', text):
        _error('mixed or unsupported Hermes YAML newlines refused')
    newline = '\r\n' if crlf else '\n'

    lines = []
    offset = 0
    parts = text.split('\n')
    for index, part in enumerate(parts):
        end = offset + len(part) + (index + 1 < len(parts))
        content = part[:-1] if part.endswith('\r') else part
        lines.append(_Line(offset, end, content))
        offset = end

    roots = []
    seen_root = False
    for index, line in enumerate(lines):
        if not _significant(line):
            continue
        if line.indent == 0 and (line.content.startswith('%') or _DOCUMENT.match(line.content)):
            _error('Hermes YAML directives and document markers are unsupported')
        if line.indent != 0:
            if not seen_root:
                _error('invalid Hermes YAML top-level indentation')
            continue
        seen_root = True
        found = _pair(line.content)
        if found is None:
            _error('top-level Hermes YAML block mapping required')
        key, inline, column = found
        if key != 'mcp_servers':
            _opaque_inline(inline)
        if any(key == row[1] for row in roots):
            _error('duplicate top-level Hermes YAML keys refused')
        roots.append((index, key, inline, column))
        if len(roots) > _MAX_ITEMS:
            _error('Hermes YAML exceeds bounded top-level scope')

    selected = [position for position, row in enumerate(roots) if row[1] == 'mcp_servers']
    if not selected:
        return text, newline, {}, {'kind': 'missing'}
    position = selected[0]
    index, _, inline, column = roots[position]
    next_index = roots[position + 1][0] if position + 1 < len(roots) else len(lines)
    stripped = inline.lstrip(' \t')
    if stripped.startswith('{'):
        plain = _plain_comment(stripped).rstrip(' \t')
        if any(_significant(line) for line in lines[index + 1:next_index]):
            _error('significant content after Hermes flow mcp_servers is unsupported')
        if re.fullmatch(r'\{[ \t]*\}', plain):
            close = inline.find('}')
            location = lines[index].start + lines[index].indent + column + close
            return text, newline, {}, {'kind': 'flow', 'close': location}
        value = _generated_flow(inline)
        return text, newline, value, {'kind': 'flow-nonempty'}
    value = _inline(inline)
    if value is not _EMPTY:
        _error('Hermes mcp_servers must be a mapping')

    parser = _Parser(lines)
    first = parser._next(index + 1, next_index)
    if first >= next_index:
        servers = {}
        child_indent = None
    else:
        if lines[first].indent == 0:
            _error('invalid Hermes YAML indentation')
        child_indent = lines[first].indent
        servers, following = parser._block(first, child_indent, 0, next_index)
        if parser._next(following, next_index) < next_index:
            _error('unsupported Hermes mcp_servers structure')
    if not isinstance(servers, dict):
        _error('Hermes mcp_servers must be a mapping')
    insertion = lines[next_index].start if next_index < len(lines) else len(text)
    return text, newline, servers, {'kind': 'block', 'insertion': insertion,
                                    'childIndent': child_indent}


def parse_servers(raw: bytes) -> dict:
    """Return only the bounded top-level mcp_servers mapping, or an empty map."""
    try:
        if not isinstance(raw, bytes):
            _error('Hermes config bytes required')
        _, _, servers, _ = _document(raw)
        if len(servers) > 100:
            _error('Hermes MCP server count exceeds bounded scope')
        if any(not isinstance(value, dict) for value in servers.values()):
            _error('Hermes MCP server entries must be mappings')
        return servers
    except RegistryError:
        raise
    except (ValueError, TypeError, OverflowError, RecursionError, UnicodeError):
        _error(suppress=True)


def _ordered_entry(entry):
    result = {'command': entry['command'], 'args': entry['args']}
    if 'env' in entry:
        result['env'] = {key: entry['env'][key] for key in sorted(entry['env'])}
    return result


def _block_entry(entry, newline):
    entry = _ordered_entry(entry)
    quote = lambda value: json.dumps(value, ensure_ascii=False)
    rows = ['  ' + _NAME + ':', '    command: ' + quote(entry['command'])]
    if entry['args']:
        rows.append('    args:')
        rows.extend('      - ' + quote(value) for value in entry['args'])
    else:
        rows.append('    args: []')
    if 'env' in entry:
        if entry['env']:
            rows.append('    env:')
            rows.extend('      ' + quote(key) + ': ' + quote(value)
                        for key, value in entry['env'].items())
        else:
            rows.append('    env: {}')
    return newline.join(rows) + newline


def add_server(raw: bytes, entry: dict) -> bytes:
    """Return one additive registry insertion, or raw for semantic idempotence."""
    try:
        _validate_facade(entry)
        text, newline, servers, location = _document(raw)
        if len(servers) > 100:
            _error('Hermes MCP server count exceeds bounded scope')
        if any(not isinstance(value, dict) for value in servers.values()):
            _error('Hermes MCP server entries must be mappings')
        if _NAME in servers:
            if servers[_NAME] == entry:
                return raw
            _error('existing native registry namespace conflicts')
        if len(servers) >= 100:
            _error('Hermes MCP server count exceeds bounded scope')
        if (location['kind'] == 'block' and servers and
                location['childIndent'] != 2):
            _error('existing Hermes MCP children require two-space indentation for insertion')
        if location['kind'] == 'flow-nonempty':
            _error('non-empty Hermes YAML flow collections are unsupported')
        if location['kind'] == 'flow':
            member = json.dumps(_NAME) + ':' + json.dumps(
                _ordered_entry(entry), ensure_ascii=False, separators=(',', ':'))
            close = location['close']
            # Preserve the existing braces and whitespace; add only the member.
            if close and text[close - 1] in ' \t':
                member += ' '
            return (text[:close] + member + text[close:]).encode('utf-8')
        generated = _block_entry(entry, newline)
        if location['kind'] == 'missing':
            insertion = len(text)
            separator = '' if not text or text.endswith('\n') else newline
            addition = separator + 'mcp_servers:' + newline + generated
        else:
            insertion = location['insertion']
            separator = '' if not insertion or text[:insertion].endswith('\n') else newline
            addition = separator + generated
        return (text[:insertion] + addition + text[insertion:]).encode('utf-8')
    except RegistryError:
        raise
    except (ValueError, TypeError, OverflowError, RecursionError, UnicodeError):
        _error(suppress=True)
