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

#include "pagx/html/importer/HTMLGlyphRunBuilder.h"
#include <algorithm>
#include <cmath>
#include <cstdio>
#include <cstdlib>
#include <fstream>
#include <unordered_map>
#include <vector>
#include "pagx/PAGXDocument.h"
#include "pagx/html/importer/HTMLDetail.h"
#include "pagx/html/importer/HTMLDiagnosticSink.h"
#include "pagx/html/importer/HTMLLayerBuilder.h"
#include "pagx/html/importer/HTMLStyleCascade.h"
#include "pagx/html/importer/HTMLValueParser.h"
#include "pagx/nodes/Fill.h"
#include "pagx/nodes/Font.h"
#include "pagx/nodes/GlyphRun.h"
#include "pagx/nodes/Image.h"
#include "pagx/nodes/Layer.h"
#include "pagx/nodes/PathData.h"
#include "pagx/nodes/SolidColor.h"
#include "pagx/nodes/Stroke.h"
#include "pagx/nodes/Text.h"
#include "pagx/types/Data.h"
#include "renderer/UTF8Utils.h"
#include "tgfx/core/Bitmap.h"
#include "tgfx/core/Font.h"
#include "tgfx/core/ImageCodec.h"
#include "tgfx/core/Path.h"
#include "tgfx/core/Typeface.h"
#include "woff2/decode.h"

namespace pagx {

using namespace pagx::html;

namespace {

constexpr uint32_t kPuaBase = 0xE000;
constexpr int kVectorUnitsPerEm = 1000;

// Reads the bytes of a font file referenced by a CSS url.
bool ReadFontFile(const std::string& path, std::vector<uint8_t>& out) {
  std::ifstream f(path, std::ios::binary | std::ios::ate);
  if (!f) return false;
  auto size = f.tellg();
  if (size <= 0) return false;
  out.resize(static_cast<size_t>(size));
  f.seekg(0, std::ios::beg);
  f.read(reinterpret_cast<char*>(out.data()), size);
  return static_cast<bool>(f);
}

// A CSS url(...) reference may be wrapped in quotes and may carry a `file://` scheme.
std::string NormalizeUrl(const std::string& raw) {
  std::string s = Trim(raw);
  if (s.size() >= 2 &&
      ((s.front() == '\'' && s.back() == '\'') || (s.front() == '"' && s.back() == '"'))) {
    s = s.substr(1, s.size() - 2);
  }
  if (s.compare(0, 7, "file://") == 0) {
    s = s.substr(7);
  }
  return s;
}

void PathToPathData(const tgfx::Path& path, PathData* pathData) {
  for (const auto& segment : path) {
    switch (segment.verb) {
      case tgfx::PathVerb::Move:
        pathData->moveTo(segment.points[0].x, segment.points[0].y);
        break;
      case tgfx::PathVerb::Line:
        pathData->lineTo(segment.points[1].x, segment.points[1].y);
        break;
      case tgfx::PathVerb::Quad:
        pathData->quadTo(segment.points[1].x, segment.points[1].y, segment.points[2].x,
                         segment.points[2].y);
        break;
      case tgfx::PathVerb::Cubic:
        pathData->cubicTo(segment.points[1].x, segment.points[1].y, segment.points[2].x,
                          segment.points[2].y, segment.points[3].x, segment.points[3].y);
        break;
      case tgfx::PathVerb::Close:
        pathData->close();
        break;
      default:
        break;
    }
  }
}

// Decomposes the exporter's per-glyph CSS matrix `matrix(a, b, c, d, e, f)` back into the
// rotation / scale / skew it was built from (see HTMLWriterText.cpp: the exporter writes
// S(sx,sy) * Skew(tanS) * R(theta)). Returns false for an identity matrix.
bool DecomposeGlyphMatrix(float a, float b, float c, float d, float& scaleX, float& scaleY,
                          float& rotationDeg, float& skewDeg) {
  if (std::fabs(a - 1.0f) < 1e-6f && std::fabs(b) < 1e-6f && std::fabs(c) < 1e-6f &&
      std::fabs(d - 1.0f) < 1e-6f) {
    return false;
  }
  float theta = std::atan2(b, d);
  float cs = std::cos(theta);
  float sn = std::sin(theta);
  float sx = a * cs - c * sn;
  float sy = b * sn + d * cs;
  if (std::fabs(sx) < 1e-6f) sx = 1.0f;
  if (std::fabs(sy) < 1e-6f) sy = 1.0f;
  float tanS = (a * sn + c * cs) / sx;
  // The exporter writes the matrix with 4 decimals, so a rotation/scale decomposes back to
  // 4.9993 instead of 5.0. Round to a precision well below visible impact so re-derived values
  // are stable across round trips (1.05 -> 1.05, 5deg -> 5deg).
  auto roundTo = [](float v, float step) { return std::round(v / step) * step; };
  scaleX = roundTo(sx, 1e-3f);
  scaleY = roundTo(sy, 1e-3f);
  rotationDeg = roundTo(theta * 180.0f / static_cast<float>(M_PI), 1e-2f);
  skewDeg = roundTo(-std::atan(tanS) * 180.0f / static_cast<float>(M_PI), 1e-2f);
  return true;
}

// Parses a CSS `transform-origin` value (`12px 24px`) into px offsets; returns (0,0) on failure.
void ParseOriginPx(const std::string& value, float& x, float& y) {
  x = 0.0f;
  y = 0.0f;
  auto tokens = SplitTopLevelWhitespace(value);
  auto parsePx = [](const std::string& token, float& out) {
    std::string t = Trim(token);
    if (t.size() > 2 &&
        (t.compare(t.size() - 2, 2, "px") == 0 || t.compare(t.size() - 2, 2, "PX") == 0)) {
      t = t.substr(0, t.size() - 2);
    }
    char* end = nullptr;
    float v = std::strtof(t.c_str(), &end);
    if (end != t.c_str() && std::isfinite(v)) {
      out = v;
      return true;
    }
    return false;
  };
  if (tokens.size() >= 1) parsePx(tokens[0], x);
  if (tokens.size() >= 2) parsePx(tokens[1], y);
}

}  // namespace

HTMLGlyphRunBuilder::HTMLGlyphRunBuilder(HTMLDiagnosticSink& diagnostics,
                                         HTMLLayerBuilder& layerBuilder,
                                         HTMLStyleCascade& styleCascade)
    : _diagnostics(diagnostics), _layerBuilder(layerBuilder), _styleCascade(styleCascade) {
}

void HTMLGlyphRunBuilder::bindDocument(PAGXDocument* document) {
  _document = document;
}

void HTMLGlyphRunBuilder::setBasePath(std::string basePath) {
  _basePath = std::move(basePath);
}

Font* HTMLGlyphRunBuilder::fontForFamily(const std::string& family) {
  if (family.empty() || _document == nullptr) {
    return nullptr;
  }
  auto it = _fontsByFamily.find(family);
  if (it != _fontsByFamily.end()) {
    return it->second;
  }
  _fontsByFamily[family] = nullptr;
  std::string url = _styleCascade.fontFaceUrl(family);
  if (url.empty()) {
    return nullptr;
  }
  url = NormalizeUrl(url);
  if (!url.empty() && !LooksAbsolutePath(url)) {
    url = _basePath + url;
  }
  std::vector<uint8_t> woff2;
  if (!ReadFontFile(url, woff2)) {
    _diagnostics.warn("html: font-face '" + family + "' file not found: " + url);
    return nullptr;
  }
  size_t finalSize = woff2::ComputeWOFF2FinalSize(woff2.data(), woff2.size());
  if (finalSize == 0) {
    _diagnostics.warn("html: failed to size WOFF2 font for '" + family + "'");
    return nullptr;
  }
  std::vector<uint8_t> ttf(finalSize);
  if (!woff2::ConvertWOFF2ToTTF(ttf.data(), ttf.size(), woff2.data(), woff2.size())) {
    _diagnostics.warn("html: failed to decode WOFF2 font for '" + family + "'");
    return nullptr;
  }
  auto typeface = tgfx::Typeface::MakeFromBytes(ttf.data(), ttf.size());
  if (!typeface) {
    _diagnostics.warn("html: failed to load typeface for '" + family + "'");
    return nullptr;
  }
  int upm = typeface->unitsPerEm();
  if (upm <= 0) upm = kVectorUnitsPerEm;
  tgfx::Font tgfxFont(typeface, static_cast<float>(upm));
  auto* font = _document->makeNode<Font>();
  font->id = family;
  font->unitsPerEm = upm;
  // PAGX glyph IDs are 1-based over `font->glyphs` (0 = missing); the typeface's glyph 0 is
  // `.notdef`, and the exporter mapped PUA `0xE000 + (glyphID - 1)` onto typeface glyph `glyphID`
  // (see Woff2FontGenerator's cmap: 0xE000 -> glyphID 1). So skip `.notdef` and keep the rest
  // in glyphID order.
  size_t glyphCount = typeface->glyphsCount();
  if (glyphCount > 0) glyphCount -= 1;
  font->glyphs.reserve(glyphCount);
  for (size_t gid = 1; gid <= glyphCount; gid++) {
    auto* glyph = _document->makeNode<Glyph>();
    tgfx::Path path = {};
    bool hasPath = tgfxFont.getPath(static_cast<tgfx::GlyphID>(gid), &path) && !path.isEmpty();
    if (hasPath) {
      glyph->path = _document->makeNode<PathData>();
      PathToPathData(path, glyph->path);
    } else {
      // Bitmap glyph (CBDT/CBLC): encode the raster as a PNG Image, like FontEmbedder does.
      tgfx::Matrix imageMatrix = {};
      auto imageCodec = tgfxFont.getImage(static_cast<tgfx::GlyphID>(gid), nullptr, &imageMatrix);
      if (imageCodec && imageCodec->width() > 0 && imageCodec->height() > 0) {
        tgfx::Bitmap bitmap(imageCodec->width(), imageCodec->height(), false, false);
        if (!bitmap.isEmpty()) {
          auto* pixels = bitmap.lockPixels();
          if (pixels != nullptr) {
            bool ok = imageCodec->readPixels(bitmap.info(), pixels);
            bitmap.unlockPixels();
            if (ok) {
              auto png = bitmap.encode(tgfx::EncodedFormat::PNG, 100);
              if (png != nullptr) {
                auto* image = _document->makeNode<Image>();
                image->data = pagx::Data::MakeWithCopy(png->data(), png->size());
                glyph->image = image;
                float fontSize = tgfxFont.getSize();
                if (fontSize > 0) {
                  glyph->offset.x = imageMatrix.getTranslateX() / fontSize * upm;
                  glyph->offset.y = imageMatrix.getTranslateY() / fontSize * upm;
                }
              }
            }
          }
        }
      }
    }
    glyph->advance = tgfxFont.getAdvance(static_cast<tgfx::GlyphID>(gid));
    font->glyphs.push_back(glyph);
  }
  _fontsByFamily[family] = font;
  return font;
}

void HTMLGlyphRunBuilder::collectGlyphSpans(const std::shared_ptr<DOMNode>& host,
                                            const HTMLInheritedStyle& inherited,
                                            std::vector<GlyphSpan>& out, int depth, float offsetX,
                                            float offsetY, Transform2D inheritedTransform) {
  if (depth > 16) return;
  for (auto child = host->getFirstChild(); child; child = child->getNextSibling()) {
    if (child->type != DOMNodeType::Element) continue;
    HTMLInheritedStyle childInherited =
        _styleCascade.resolveInheritedStyle(child, inherited, false);
    if (child->name == "span") {
      std::string text;
      for (auto t = child->getFirstChild(); t; t = t->getNextSibling()) {
        if (t->type == DOMNodeType::Text) text += t->name;
      }
      if (text.empty()) continue;
      int32_t codepoint = 0;
      DecodeUTF8(text.data(), text.size(), &codepoint);
      if (codepoint < static_cast<int32_t>(kPuaBase)) continue;
      GlyphSpan span;
      span.glyphID = static_cast<uint16_t>(codepoint - kPuaBase + 1);
      // The WOFF2 family name is the first entry of the CSS font-family stack; it is not an
      // installed font so `primaryFontFamily` may have skipped past it.
      auto tokens = ParseFontFamilyTokens(childInherited.fontFamily);
      span.fontFamily = tokens.empty() ? childInherited.primaryFontFamily : tokens.front();
      span.fontSize = childInherited.fontSizePx;
      span.color = childInherited.resolvedTextColor;
      span.fillImage = childInherited.textFillImage;
      span.fillSolid = childInherited.textFillSolid;
      span.fillSolidSet = childInherited.textFillSolidSet;
      span.strokeWidth = childInherited.textStrokeWidthPx;
      span.strokeColor = childInherited.textStrokeColor;
      HTMLBoxAttributes box = _styleCascade.computeBoxAttributes(child);
      span.left = offsetX + (std::isnan(box.leftPx) ? 0.0f : box.leftPx);
      span.top = offsetY + (std::isnan(box.topPx) ? 0.0f : box.topPx);
      Transform2D glyphTransform = inheritedTransform;
      if (box.transform.valid) {
        float ox = 0.0f, oy = 0.0f;
        ParseOriginPx(box.transform.originValue, ox, oy);
        glyphTransform = {box.transform.pose.getRowColumn(0, 0),
                          box.transform.pose.getRowColumn(1, 0),
                          box.transform.pose.getRowColumn(0, 1),
                          box.transform.pose.getRowColumn(1, 1),
                          box.transform.pose.getRowColumn(0, 3),
                          box.transform.pose.getRowColumn(1, 3),
                          ox,
                          oy,
                          true};
      }
      if (glyphTransform.valid) {
        float sx = 1.0f, sy = 1.0f, rot = 0.0f, skew = 0.0f;
        if (DecomposeGlyphMatrix(glyphTransform.a, glyphTransform.b, glyphTransform.c,
                                 glyphTransform.d, sx, sy, rot, skew)) {
          span.hasTransform = true;
          span.scaleX = sx;
          span.scaleY = sy;
          span.rotation = rot;
          span.skew = skew;
          span.m00 = glyphTransform.a;
          span.m10 = glyphTransform.b;
          span.m01 = glyphTransform.c;
          span.m11 = glyphTransform.d;
          span.tx = glyphTransform.e;
          span.ty = glyphTransform.f;
          span.originX = glyphTransform.originX;
          span.originY = glyphTransform.originY;
        }
      }
      out.push_back(span);
    } else {
      HTMLBoxAttributes childBox = _styleCascade.computeBoxAttributes(child);
      float nextX = offsetX + (std::isnan(childBox.leftPx) ? 0.0f : childBox.leftPx);
      float nextY = offsetY + (std::isnan(childBox.topPx) ? 0.0f : childBox.topPx);
      // The snapshot wraps each glyph in a positioned div that may carry the per-glyph transform
      // (the exporter's matrix on the glyph span becomes the wrapper's transform).
      Transform2D carry = inheritedTransform;
      if (childBox.transform.valid) {
        ParseOriginPx(childBox.transform.originValue, carry.originX, carry.originY);
        carry = {childBox.transform.pose.getRowColumn(0, 0),
                 childBox.transform.pose.getRowColumn(1, 0),
                 childBox.transform.pose.getRowColumn(0, 1),
                 childBox.transform.pose.getRowColumn(1, 1),
                 childBox.transform.pose.getRowColumn(0, 3),
                 childBox.transform.pose.getRowColumn(1, 3),
                 carry.originX,
                 carry.originY,
                 true};
      }
      collectGlyphSpans(child, childInherited, out, depth + 1, nextX, nextY, carry);
    }
  }
}

Text* HTMLGlyphRunBuilder::buildTextLayer(const std::vector<GlyphSpan>& spans,
                                          const HTMLBoxAttributes& containerBox,
                                          const HTMLInheritedStyle& inherited) {
  (void)containerBox;
  (void)inherited;
  if (spans.empty()) return nullptr;
  const auto& first = spans.front();
  Font* font = fontForFamily(first.fontFamily);
  if (font == nullptr) return nullptr;

  // Holds the run in host-relative coordinates. The first glyph anchors the run; later glyphs
  // carry their x/y delta through per-glyph offsets.
  auto* text = _document->makeNode<Text>();
  auto* run = _document->makeNode<GlyphRun>();
  run->font = font;
  run->fontSize = first.fontSize;
  float baseX = first.left;
  float baseY = first.top + first.fontSize;
  run->x = baseX;
  run->y = baseY;
  for (const auto& span : spans) {
    run->glyphs.push_back(span.glyphID);
    float x = span.left;
    float y = span.top + span.fontSize;
    run->xOffsets.push_back(x - baseX);
    Point pos = {};
    pos.x = 0.0f;
    pos.y = y - baseY;
    run->positions.push_back(pos);
    if (span.hasTransform) {
      run->scales.push_back(Point{span.scaleX, span.scaleY});
      run->rotations.push_back(span.rotation);
      run->skews.push_back(span.skew);
      Point anchor = {};
      const auto& glyphList = font->glyphs;
      float glyphAdvance = 0.0f;
      if (span.glyphID >= 1 && span.glyphID <= glyphList.size()) {
        glyphAdvance = glyphList[span.glyphID - 1]->advance;
      }
      float defaultAnchorX =
          glyphAdvance * 0.5f * (span.fontSize / static_cast<float>(font->unitsPerEm));
      if (std::fabs(span.originX) > 1e-4f || std::fabs(span.originY) > 1e-4f) {
        // The TextPath glyph rendering writes `rotate(deg)` about a CSS transform-origin given in
        // the span box; the span box top sits at `posY - fontSize`, so the pivot in GlyphRun
        // (baseline-relative) coordinates is (originX, originY - fontSize). GlyphRun anchors are
        // offsets relative to the default anchor (advance * 0.5, 0).
        anchor.x = span.originX - defaultAnchorX;
        anchor.y = span.originY - span.fontSize;
        // The renderer composes the per-glyph pose as `R(p + a + pos) - a` (tgfx's `pre*`
        // helpers multiply on the right), i.e. it rotates the glyph position together with the
        // outline. Compensate so the glyph lands where the exporter's CSS rotate() about the
        // transform-origin put it: `R(p) + P - R*(ox, oy')` where `P = (posX + ox, posY + oy')`.
        // With a = 0 (anchor = -defaultAnchorX): `pos' = R^-1(P) - (ox, oy')`.
        float ox = span.originX;
        float oy = span.originY - span.fontSize;
        float rad = span.rotation * static_cast<float>(M_PI) / 180.0f;
        float cs = std::cos(rad), sn = std::sin(rad);
        float px = span.left + ox;
        float py = span.top + span.fontSize + oy;
        float invX = px * cs + py * sn;
        float invY = -px * sn + py * cs;
        run->positions.back().x = invX - ox - run->x - run->xOffsets.back();
        run->positions.back().y = invY - oy - run->y;
        anchor.x = -defaultAnchorX;
        anchor.y = 0.0f;
      } else {
        // Solve the anchor from the exporter's matrix (see HTMLWriterText.cpp):
        //   txFull = m00*(ax+posX) + m01*(ay+cssTop) - ax
        //   tyFull = m10*(ax+posX) + m11*(ay+cssTop) - ay
        float posX = span.left;
        float cssTop = span.top;
        float txFull = span.tx + posX;
        float tyFull = span.ty + cssTop;
        float A = span.m00 - 1.0f, B = span.m01, C = span.m10, D = span.m11 - 1.0f;
        float det = A * D - B * C;
        if (std::fabs(det) > 1e-6f) {
          float rhs1 = txFull - span.m00 * posX - span.m01 * cssTop;
          float rhs2 = tyFull - span.m10 * posX - span.m11 * cssTop;
          float ax = (rhs1 * D - B * rhs2) / det;
          float ay = (A * rhs2 - rhs1 * C) / det;
          anchor.x = ax - defaultAnchorX;
          anchor.y = ay;
          // The matrix's 4-decimal rounding yields a sub-0.05px anchor each round, and that
          // feeds back into the next matrix (anchor drifts a little more every round). Snap the
          // noise to the natural "no anchor override" value so the run is a fixed point.
          // The solve divides by det = |R - I| ≈ 2(1 - cos θ), so a small rotation (3°) has a
          // small determinant and the 4-decimal matrix rounding amplifies to ~0.1px of anchor
          // noise that drifts a little every round. Snap the noise to the two natural pivots:
          // the default anchor (0) or the glyph origin (-defaultAnchorX, which is what the
          // origin=0 CSS transform-origin compensation produces).
          constexpr float kAnchorNoise = 0.5f;
          if (std::fabs(anchor.x) < kAnchorNoise) {
            anchor.x = 0.0f;
          } else if (std::fabs(anchor.x + defaultAnchorX) < kAnchorNoise) {
            anchor.x = -defaultAnchorX;
          }
          if (std::fabs(anchor.y) < kAnchorNoise) anchor.y = 0.0f;
        }
      }
      run->anchors.push_back(anchor);
    }
  }
  text->glyphRuns.push_back(run);
  return text;
}

// Builds the Fill from the first glyph's paint (the exporter paints all glyphs of a run with the
// same fill; per-glyph color is not part of the GlyphRun model).
Fill* HTMLGlyphRunBuilder::buildTextFill(const std::vector<GlyphSpan>& spans) {
  if (spans.empty()) return nullptr;
  const auto& first = spans.front();
  if (first.fillSolidSet) {
    return _layerBuilder.buildSolidFill(first.fillSolid);
  }
  if (!first.fillImage.empty()) {
    auto* fill = _document->makeNode<Fill>();
    fill->color = _layerBuilder.parseGradientByValue(first.fillImage);
    if (fill->color) {
      return fill;
    }
  }
  return _layerBuilder.buildSolidFill(first.color);
}

Stroke* HTMLGlyphRunBuilder::buildTextStroke(const std::vector<GlyphSpan>& spans) {
  if (spans.empty()) return nullptr;
  const auto& first = spans.front();
  if (std::isnan(first.strokeWidth) || first.strokeWidth <= 0.0f) {
    return nullptr;
  }
  auto* stroke = _document->makeNode<Stroke>();
  auto* solid = _document->makeNode<SolidColor>();
  solid->color = first.strokeColor;
  stroke->color = solid;
  stroke->width = first.strokeWidth;
  stroke->align = StrokeAlign::Center;
  return stroke;
}

Layer* HTMLGlyphRunBuilder::rebuild(const std::shared_ptr<DOMNode>& host,
                                    const HTMLBoxAttributes& containerBox,
                                    const HTMLInheritedStyle& inherited) {
  std::vector<GlyphSpan> spans;
  collectGlyphSpans(host, inherited, spans, 0, 0.0f, 0.0f, Transform2D{});
  if (spans.empty()) {
    return nullptr;
  }
  auto* text = buildTextLayer(spans, containerBox, inherited);
  if (text == nullptr) {
    return nullptr;
  }
  auto layer = _document->makeNode<Layer>();
  auto box = containerBox;
  _layerBuilder.applySizeAndPosition(layer, box);
  _layerBuilder.applyLayerAttributes(layer, host, box);
  _layerBuilder.applyBoxTransform(layer, box, host->name);
  layer->contents.push_back(text);
  if (auto* fill = buildTextFill(spans)) {
    layer->contents.push_back(fill);
  }
  if (auto* stroke = buildTextStroke(spans)) {
    layer->contents.push_back(stroke);
  }
  return layer;
}

}  // namespace pagx
