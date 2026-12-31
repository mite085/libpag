/////////////////////////////////////////////////////////////////////////////////////////////////
//
//  Tencent is pleased to support the open source community by making libpag available.
//
//  Copyright (C) 2026 Tencent. All rights reserved.
//
//  Licensed under the Apache License, Version 2.0 (the "License"); you may not use this file
//  except in compliance with the License. You may obtain a copy of the License at
//
//      http://www.apache.org/licenses/LICENSE-2.0
//
//  unless required by applicable law or agreed to in writing, software distributed under the
//  license is distributed on an "as is" basis, without warranties or conditions of any kind,
//  either express or implied. see the license for the specific language governing permissions
//  and limitations under the license.
//
/////////////////////////////////////////////////////////////////////////////////////////////////

#pragma once

#include <cmath>
#include <memory>
#include <string>
#include <unordered_map>
#include <vector>
#include "pagx/html/importer/HTMLBoxAttributes.h"
#include "pagx/types/Color.h"

namespace pagx {

struct DOMNode;
class Fill;
class Font;
class Stroke;
class HTMLDiagnosticSink;
class HTMLLayerBuilder;
class HTMLStyleCascade;
class Layer;
class PAGXDocument;
class Text;

/**
 * Rebuilds PAGX glyph-run text from the HTML the exporter wrote for a `GlyphRun` text node.
 *
 * The HTML exporter renders a `Text` with `GlyphRun` children as a group of absolutely-positioned
 * `<span>`s, one per glyph, each carrying a PUA character (`0xE000 + glyphID - 1`) in a WOFF2 font
 * referenced by an `@font-face` rule. The semantic `data-pagx-text` host attribute is empty for
 * such a text (the glyphs carry no readable string), so the regular text-host restore cannot
 * rebuild it. This builder reads the WOFF2 font back through the `@font-face` URL, decodes it to
 * a TrueType/OpenType face, extracts the glyph outlines and advances, and reconstructs a
 * `Text` node with one or more `GlyphRun` children from the per-glyph `<span>` geometry.
 */
class HTMLGlyphRunBuilder {
 public:
  HTMLGlyphRunBuilder(HTMLDiagnosticSink& diagnostics, HTMLLayerBuilder& layerBuilder,
                      HTMLStyleCascade& styleCascade);

  /** Wires the document handle. Must be called once after the document has been constructed. */
  void bindDocument(PAGXDocument* document);

  /** Sets the directory used to resolve the `@font-face` `url(...)` relative font paths. */
  void setBasePath(std::string basePath);

  /**
   * Rebuilds a glyph-run `Text` for a `data-pagx-text` host with no readable text string. The
   * host's descendants are the exporter's per-glyph `<span>`s (with optional wrapper `<div>`s).
   * Returns nullptr when the host has no glyph span or no font can be resolved.
   */
  Layer* rebuild(const std::shared_ptr<DOMNode>& host, const HTMLBoxAttributes& containerBox,
                 const HTMLInheritedStyle& inherited);

 private:
  struct GlyphSpan {
    uint16_t glyphID = 0;
    std::string fontFamily = {};
    float fontSize = 0.0f;
    float left = 0.0f;
    float top = 0.0f;
    // Per-glyph linear transform decomposed from the exporter's CSS matrix or identity.
    bool hasTransform = false;
    float scaleX = 1.0f;
    float scaleY = 1.0f;
    float rotation = 0.0f;
    float skew = 0.0f;
    float anchorX = 0.0f;
    float anchorY = 0.0f;
    // Raw CSS matrix `matrix(a,b,c,d,e,f)` (only meaningful when hasTransform is true).
    float m00 = 1.0f;
    float m10 = 0.0f;
    float m01 = 0.0f;
    float m11 = 1.0f;
    float tx = 0.0f;
    float ty = 0.0f;
    // CSS `transform-origin` of the transform (px); (0,0) for the exporter's per-glyph matrix
    // form, non-zero for the TextPath glyph rendering (rotate() about the glyph's advance).
    float originX = 0.0f;
    float originY = 0.0f;
    Color color = {0, 0, 0, 1, ColorSpace::SRGB};
    // Gradient fill / stroke come from the glyph's CSS (`background-clip:text` gradient,
    // `-webkit-text-stroke`); the run uses the first glyph's paint.
    std::string fillImage = {};
    Color fillSolid = {0, 0, 0, 1, ColorSpace::SRGB};
    bool fillSolidSet = false;
    float strokeWidth = NAN;
    Color strokeColor = {0, 0, 0, 1, ColorSpace::SRGB};
  };

  struct Transform2D {
    float a = 1.0f;
    float b = 0.0f;
    float c = 0.0f;
    float d = 1.0f;
    float e = 0.0f;
    float f = 0.0f;
    float originX = 0.0f;
    float originY = 0.0f;
    bool valid = false;
  };
  void collectGlyphSpans(const std::shared_ptr<DOMNode>& host,
                         const HTMLInheritedStyle& inherited, std::vector<GlyphSpan>& out,
                         int depth, float offsetX, float offsetY,
                         Transform2D inheritedTransform);
  Font* fontForFamily(const std::string& family);
  Text* buildTextLayer(const std::vector<GlyphSpan>& spans, const HTMLBoxAttributes& containerBox,
                       const HTMLInheritedStyle& inherited);
  Fill* buildTextFill(const std::vector<GlyphSpan>& spans);
  Stroke* buildTextStroke(const std::vector<GlyphSpan>& spans);

  HTMLDiagnosticSink& _diagnostics;
  HTMLLayerBuilder& _layerBuilder;
  HTMLStyleCascade& _styleCascade;
  PAGXDocument* _document = nullptr;
  std::string _basePath = {};
  std::unordered_map<std::string, Font*> _fontsByFamily = {};
};

}  // namespace pagx
