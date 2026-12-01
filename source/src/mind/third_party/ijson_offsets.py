# Vendored-From: https://github.com/ICRAR/ijson
# Commit: b5dfaa02897c9db5e50402a9fc9663a17758b1f7
# Path: src/ijson/backends/python.py#L54-L126
# SPDX-License-Identifier: BSD-3-Clause
# Copyright (c) 2010, Ivan Sagalaev
# Modified-By-Koan: byte offsets; pull reader; emit bounded root-array values;
# validate completed values with the standard JSON decoder, no coroutine dependencies.
"""Byte-preserving root-object streaming, adapted from ijson's Lexer.

String lexemes use the upstream quote/backslash scan. Completed root-array
values are released individually; the caller never holds the document tree.
"""
import json
import re
import codecs
from collections import namedtuple

# BSD-3-Clause: Copyright (c) 2010, Ivan Sagalaev. All rights reserved.
# Redistribution and use in source and binary forms, with or without modification,
# are permitted provided that: source retains this notice, conditions and disclaimer;
# binary redistributions reproduce them in accompanying materials; neither ijson
# nor contributors' names endorse derived products without prior written permission.
# THIS SOFTWARE IS PROVIDED BY THE REGENTS AND CONTRIBUTORS ``AS IS'' AND ANY
# EXPRESS OR IMPLIED WARRANTIES, INCLUDING MERCHANTABILITY AND FITNESS FOR A
# PARTICULAR PURPOSE, ARE DISCLAIMED. IN NO EVENT SHALL THE REGENTS OR CONTRIBUTORS
# BE LIABLE FOR DIRECT, INDIRECT, INCIDENTAL, SPECIAL, EXEMPLARY OR CONSEQUENTIAL
# DAMAGES (INCLUDING PROCUREMENT OF SUBSTITUTE GOODS OR SERVICES, LOSS OF USE,
# DATA OR PROFITS, OR BUSINESS INTERRUPTION), HOWEVER CAUSED AND ON ANY THEORY
# OF LIABILITY, WHETHER CONTRACT, STRICT LIABILITY OR TORT (INCLUDING NEGLIGENCE
# OR OTHERWISE), ARISING FROM USE, EVEN IF ADVISED OF THE POSSIBILITY OF SUCH DAMAGE.

_SPECIAL = re.compile(br'["{}\[\]]')
_WS = b' \t\r\n'
Span = namedtuple('Span', 'offset length')
_STRING_SPECIAL = re.compile(br'["\\\x00-\x1f]')
_NUMBER = re.compile(br'-?(?:0|[1-9][0-9]*)(?:\.[0-9]+)?(?:[eE][+-]?[0-9]+)?\Z')


def _pairs(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError('invalid')
        result[key] = value
    return result


def decode(raw):
    def invalid(value):
        raise ValueError('invalid')
    return json.loads(raw, object_pairs_hook=_pairs, parse_constant=invalid)


class Reader:
    def __init__(self, stream):
        self.stream, self.buf, self.pos, self.base = stream, b'', 0, 0

    @property
    def offset(self):
        return self.base + self.pos

    def fill(self):
        if self.pos < len(self.buf):
            return True
        self.base += len(self.buf)
        self.buf, self.pos = self.stream.read(65536), 0
        return bool(self.buf)

    def peek(self):
        return self.buf[self.pos:self.pos+1] if self.fill() else b''

    def take(self, expected=None):
        char = self.peek()
        if not char or (expected is not None and char != expected):
            raise ValueError('invalid')
        self.pos += 1
        return char

    def space(self):
        while self.peek() and self.peek() in _WS:
            self.pos += 1

    def value(self, limit=None):
        self.space()
        start = self.offset
        pieces, size, stack = [], 0, []
        finished = False
        quoted, escaped, composite = False, False, self.peek() in (b'{', b'[')
        if not self.peek():
            raise ValueError('invalid')
        while self.fill():
            begin = self.pos
            while self.pos < len(self.buf):
                char = self.buf[self.pos:self.pos+1]
                if quoted:
                    # Same quote scan as ijson Lexer, retaining byte positions.
                    end = self.buf.find(b'"', self.pos)
                    if end < 0:
                        end = len(self.buf)
                    escpos = end - 1
                    while escpos >= self.pos and self.buf[escpos:escpos+1] == b'\\':
                        escpos -= 1
                    slashes = end - 1 - escpos
                    if escpos < self.pos and escaped:
                        slashes += 1
                    escaped = bool(slashes % 2)
                    self.pos = end
                    if end == len(self.buf):
                        break
                    self.pos += 1
                    if not escaped:
                        quoted = False
                        if not composite:
                            finished = True
                            break
                    escaped = False
                    continue
                if char == b'"':
                    quoted = True
                    self.pos += 1
                elif char in (b'{', b'['):
                    stack.append(char)
                    self.pos += 1
                elif char in (b'}', b']'):
                    if not stack:
                        finished = True
                        break
                    if stack.pop() != (b'{' if char == b'}' else b'['):
                        raise ValueError('invalid')
                    self.pos += 1
                    if not stack:
                        finished = True
                        break
                elif not composite and (char in _WS or char == b','):
                    finished = True
                    break
                else:
                    # Jump to the next structural character for opaque content.
                    if composite:
                        match = _SPECIAL.search(self.buf, self.pos)
                        self.pos = match.start() if match else len(self.buf)
                    else:
                        self.pos += 1
            piece = self.buf[begin:self.pos]
            size += len(piece)
            if limit is not None and size > limit:
                raise ValueError('node_oversize')
            pieces.append(piece)
            if finished:
                break
        if quoted or stack or not size:
            raise ValueError('invalid')
        raw = b''.join(pieces)
        return start, raw, decode(raw)

    def skip(self):
        """Validate an opaque value without retaining its strings or subtree."""
        self.space()
        start = self.offset
        char = self.peek()
        if char == b'"':
            self.take()
            decoder = codecs.getincrementaldecoder('utf8')()
            while self.fill():
                match = _STRING_SPECIAL.search(self.buf, self.pos)
                end = match.start() if match else len(self.buf)
                decoder.decode(self.buf[self.pos:end])
                self.pos = end
                if not match:
                    continue
                decoder.decode(b'', final=True)
                char = self.take()
                if char == b'"':
                    return Span(start, self.offset-start)
                if char != b'\\':
                    raise ValueError('invalid')
                escape = self.take()
                if escape == b'u':
                    for _ in range(4):
                        if self.take() not in b'0123456789abcdefABCDEF':
                            raise ValueError('invalid')
                elif escape not in b'"\\/bfnrt':
                    raise ValueError('invalid')
                decoder = codecs.getincrementaldecoder('utf8')()
            raise ValueError('invalid')
        if char in (b'{', b'['):
            opening = self.take()
            closing = b'}' if opening == b'{' else b']'
            self.space()
            keys = set()
            if self.peek() != closing:
                while True:
                    if opening == b'{':
                        _, _, key = self.value()
                        if not isinstance(key, str) or key in keys:
                            raise ValueError('invalid')
                        keys.add(key)
                        self.space()
                        self.take(b':')
                    self.skip()
                    self.space()
                    if self.peek() != b',':
                        break
                    self.take()
            self.take(closing)
            return Span(start, self.offset-start)
        # Literals and JSON numbers contain no unbounded payload strings.
        _, raw, _ = self.value()
        return Span(start, len(raw))

    def string_array(self):
        self.space()
        start = self.offset
        self.take(b'[')
        self.space()
        if self.peek() != b']':
            while True:
                self.space()
                if self.peek() != b'"' or self.skip().length == 2:
                    raise ValueError('invalid')
                self.space()
                if self.peek() != b',':
                    break
                self.take()
        self.take(b']')
        return Span(start, self.offset-start)

    def object_projection(self, fields, max_bytes, *, row=False):
        """Retain bounded fields while validating and spanning an entire object."""
        self.space()
        start = self.offset
        if self.peek() != b'{':
            span = self.skip()
            return span, None
        self.take()
        self.space()
        result, keys = {}, set()
        if self.peek() != b'}':
            while True:
                _, _, key = self.value()
                if not isinstance(key, str) or key in keys:
                    raise ValueError('invalid')
                keys.add(key)
                self.space()
                self.take(b':')
                self.space()
                kind = self.peek()
                if row and key in ('recordings', 'occurrences', 'tree_confirmations', 'pictures') and kind != b'[':
                    raise ValueError('invalid')
                span = self.string_array() if row and key == 'recordings' else self.skip()
                if key in fields:
                    if key == 'evidence_times' or span.length > max_bytes:
                        result[key] = '' if kind == b'"' and key in ('first_seen', 'last_seen') else span
                    else:
                        position = self.stream.tell()
                        self.stream.seek(span.offset)
                        try:
                            result[key] = decode(self.stream.read(span.length))
                        finally:
                            self.stream.seek(position)
                self.space()
                if self.peek() != b',':
                    break
                self.take()
        self.take(b'}')
        return Span(start, self.offset-start), result

    def decode_span(self, span):
        position = self.stream.tell()
        self.stream.seek(span.offset)
        try:
            return decode(self.stream.read(span.length))
        finally:
            self.stream.seek(position)


def root_values(stream, *, node_max_bytes=1024*1024, opaque_fields=(), projected_fields=None,
                projected_rows=None):
    """Yield (field, array_index_or_None, offset, raw, decoded).

    Array boundaries use index -1 (start) and -2 (end); empty arrays are
    represented too. Non-array root fields are single completed JSON values.
    """
    reader = Reader(stream)
    reader.space()
    reader.take(b'{')
    reader.space()
    keys = set()
    if reader.peek() != b'}':
        while True:
            _, _, name = reader.value()
            if not isinstance(name, str) or name in keys:
                raise ValueError('invalid')
            keys.add(name)
            reader.space()
            reader.take(b':')
            reader.space()
            if name in opaque_fields:
                kind = reader.peek()
                span = reader.skip()
                yield name, None, span.offset, span, [] if kind == b'[' else None
            elif name in (projected_fields or {}):
                span, value = reader.object_projection(projected_fields[name], node_max_bytes)
                yield name, None, span.offset, span, value
            elif reader.peek() == b'[':
                reader.take()
                yield name, -1, reader.offset-1, b'', None
                reader.space()
                index = 0
                if reader.peek() != b']':
                    while True:
                        if name in (projected_rows or {}):
                            raw, value = reader.object_projection(projected_rows[name], node_max_bytes, row=name != 'coverage_gaps')
                            offset = raw.offset
                            if raw.length <= node_max_bytes:
                                value = reader.decode_span(raw)
                        else:
                            offset, raw, value = reader.value(node_max_bytes if name == 'nodes' else None)
                        yield name, index, offset, raw, value
                        index += 1
                        reader.space()
                        if reader.peek() != b',':
                            break
                        reader.take()
                reader.take(b']')
                yield name, -2, reader.offset-1, b'', None
            else:
                offset, raw, value = reader.value()
                yield name, None, offset, raw, value
            reader.space()
            if reader.peek() != b',':
                break
            reader.take()
            reader.space()
    reader.take(b'}')
    reader.space()
    if reader.peek():
        raise ValueError('invalid')
