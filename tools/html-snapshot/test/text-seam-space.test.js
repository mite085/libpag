'use strict';

// Seam-space regression: rich-text runs are sibling inline <span> elements. The text node inside
// each span has no siblings, so the previous/next sibling of the inline parent (skipping pretty
// whitespace text nodes) must be consulted when deciding whether a trailing/leading space survives.

const { HELPERS_SRC, PAYLOAD_CONSTANTS_SRC } = require('../dist/lib/browser-snapshot');

function fakeComputed() {
  return {
    display: 'inline',
    visibility: 'visible',
    opacity: '1',
    animationName: 'none',
    getPropertyValue: () => '',
  };
}

function makeScope() {
  return new Function(
    'Node',
    'getComputedStyle',
    HELPERS_SRC + '\n' + PAYLOAD_CONSTANTS_SRC + '\nreturn { boundarySpacePreservation };',
  )({ TEXT_NODE: 3, ELEMENT_NODE: 1 }, fakeComputed);
}

function makeInlineSpan() {
  return {
    nodeType: 1,
    parentElement: null,
    previousSibling: null,
    nextSibling: null,
  };
}

function makeText(parent, value) {
  return {
    nodeType: 3,
    nodeValue: value,
    parentElement: parent,
    previousSibling: null,
    nextSibling: null,
  };
}

describe('boundarySpacePreservation for rich-text inline spans', () => {
  test('keeps the trailing space of an inline run followed by another inline run', () => {
    const scope = makeScope();
    const nextSpan = makeInlineSpan();
    const span = makeInlineSpan();
    span.nextSibling = nextSpan;
    nextSpan.previousSibling = span;
    const text = makeText(span, 'Beautiful ');
    expect(scope.boundarySpacePreservation(text, fakeComputed())).toEqual({
      leading: false,
      trailing: true,
    });
  });

  test('skips pretty-printing whitespace text nodes between inline runs', () => {
    const scope = makeScope();
    const nextSpan = makeInlineSpan();
    const whitespace = { nodeType: 3, nodeValue: '\n  ' };
    whitespace.nextSibling = nextSpan;
    nextSpan.previousSibling = whitespace;
    const span = makeInlineSpan();
    span.nextSibling = whitespace;
    whitespace.previousSibling = span;
    const text = makeText(span, 'Hello ');
    expect(scope.boundarySpacePreservation(text, fakeComputed()).trailing).toBe(true);
  });

  test('does not invent a seam at a block boundary or without a following inline sibling', () => {
    const scope = makeScope();
    const span = makeInlineSpan();
    const text = makeText(span, 'Hello ');
    expect(scope.boundarySpacePreservation(text, fakeComputed()).trailing).toBe(false);
  });
});
