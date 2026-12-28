'use strict';

// Regression tests for the inline-SVG wrapper layout decision: the synthetic
// flex-centring + overflow:hidden wrapper is only kept when the SVG box has
// visual clipping/rounding that needs it. Plain inline SVGs use a block-level
// inner SVG so the wrapper no longer materialises a clipping/layout Layer on
// every PAGX export/import round-trip.

const { HELPERS_SRC, PAYLOAD_CONSTANTS_SRC } = require('../dist/lib/browser-snapshot');

const payloadScope = new Function(
  HELPERS_SRC + '\n' + PAYLOAD_CONSTANTS_SRC +
  '\nreturn { buildStyle, svgWrapperNeedsLegacyLayout };',
)();

function computedWith(props) {
  return {
    getPropertyValue: (prop) => (prop in props ? props[prop] : ''),
    transform: 'none',
    transformOrigin: '',
    animationName: 'none',
  };
}

describe('svgWrapperNeedsLegacyLayout', () => {
  test('plain inline SVG does not need the synthetic flex/clip wrapper', () => {
    expect(payloadScope.svgWrapperNeedsLegacyLayout(computedWith({ overflow: 'hidden' }))).toBe(false);
  });

  test('box visuals keep the legacy centred/clipped wrapper', () => {
    expect(payloadScope.svgWrapperNeedsLegacyLayout(computedWith({
      'background-color': 'rgb(255, 0, 0)',
    }))).toBe(true);
    expect(payloadScope.svgWrapperNeedsLegacyLayout(computedWith({
      'border-top-width': '1px',
    }))).toBe(true);
    expect(payloadScope.svgWrapperNeedsLegacyLayout(computedWith({
      'box-shadow': '0 1px 2px black',
    }))).toBe(true);
    expect(payloadScope.svgWrapperNeedsLegacyLayout(computedWith({
      filter: 'blur(2px)',
    }))).toBe(true);
  });

  test('rounded SVG box keeps the legacy wrapper so corners stay clipped', () => {
    expect(payloadScope.svgWrapperNeedsLegacyLayout(computedWith({
      'border-top-left-radius': '8px',
    }))).toBe(true);
  });
});

describe('buildStyle omitOverflow', () => {
  const computed = computedWith({ overflow: 'hidden' });

  test('default keeps the computed overflow declaration', () => {
    const style = payloadScope.buildStyle(0, 0, 120, 60, computed, { box: true, colorOnly: true });
    expect(style).toContain('overflow: hidden');
  });

  test('omitOverflow drops the synthetic wrapper overflow', () => {
    const style = payloadScope.buildStyle(0, 0, 120, 60, computed, {
      box: true, colorOnly: true, omitOverflow: true,
    });
    expect(style).not.toContain('overflow');
  });
});
