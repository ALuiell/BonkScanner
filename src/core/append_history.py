"""Immutable append-only history with shared, balanced blocks.

Every revision can safely outlive the current recording. Appending copies at
most one small tail block and the logarithmic root directory, never the full
prefix. Random indexing is logarithmic and iteration is linear.
"""
from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from itertools import islice
from operator import index as as_index
from typing import Any

_BLOCK = 64


@dataclass(frozen=True, slots=True)
class _Tree:
    size: int
    values: tuple = ()
    left: _Tree | None = None
    right: _Tree | None = None

    def __iter__(self):
        if self.left is None:
            yield from self.values
        else:
            yield from self.left
            yield from self.right

    def with_last(self, value):
        if self.left is None:
            return _Tree(self.size, self.values[:-1] + (value,))
        return _Tree(self.size, left=self.left, right=self.right.with_last(value))

    def subtree(self, start, size):
        node = self
        while node.size > size and node.left is not None:
            if start < node.left.size:
                node = node.left
            else:
                start -= node.left.size
                node = node.right
        return node if start == 0 and node.size == size else None

    def at(self, index):
        node = self
        while node.left is not None:
            if index < node.left.size:
                node = node.left
            else:
                index -= node.left.size
                node = node.right
        return node.values[index]


@dataclass(frozen=True, slots=True, eq=False)
class SnapshotHistory(Sequence):
    _roots: tuple[_Tree, ...] = ()
    _tail: tuple = ()
    _length: int = 0
    __hash__ = None

    def append(self, value: Any) -> SnapshotHistory:
        tail = self._tail + (value,)
        if len(tail) < _BLOCK:
            return SnapshotHistory(self._roots, tail, self._length + 1)
        node = _Tree(_BLOCK, tail)
        roots = self._roots
        # Binary carry: full blocks with equal size form one balanced tree.
        while roots and roots[-1].size == node.size:
            left, roots = roots[-1], roots[:-1]
            node = _Tree(left.size + node.size, left=left, right=node)
        return SnapshotHistory(roots + (node,), (), self._length + 1)

    def extend(self, values):
        history = self
        for value in values:
            history = history.append(value)
        return history

    def replace_last(self, value):
        if not self._length:
            raise IndexError("Empty history")
        if self._tail:
            return SnapshotHistory(self._roots, self._tail[:-1] + (value,), self._length)
        return SnapshotHistory(self._roots[:-1] + (self._roots[-1].with_last(value),),
                               (), self._length)

    def _subtree(self, start, size):
        for root in self._roots:
            if start < root.size:
                return root.subtree(start, size)
            start -= root.size
        return None

    def extends(self, previous):
        """Prove prefix sharing by identity, without scanning old observations."""
        if not isinstance(previous, SnapshotHistory) or len(previous) > len(self):
            return False
        if previous is self:
            return True
        start = 0
        for root in previous._roots:
            if self._subtree(start, root.size) is not root:
                return False
            start += root.size
        return all(self[start + i] is value for i, value in enumerate(previous._tail))

    def __len__(self):
        return self._length

    def __iter__(self):
        for root in self._roots:
            yield from root
        yield from self._tail

    def __getitem__(self, key):
        if isinstance(key, slice):
            start, stop, step = key.indices(self._length)
            if step > 0 and start == 0:
                return tuple(islice(self, start, stop, step))
            return tuple(self[i] for i in range(start, stop, step))
        index = as_index(key)
        if index < 0:
            index += self._length
        if not 0 <= index < self._length:
            raise IndexError(key)
        for root in self._roots:
            if index < root.size:
                return root.at(index)
            index -= root.size
        return self._tail[index]

    def __eq__(self, other):
        if self is other:
            return True
        if not isinstance(other, (SnapshotHistory, tuple)):
            return NotImplemented
        return len(self) == len(other) and all(a == b for a, b in zip(self, other))
