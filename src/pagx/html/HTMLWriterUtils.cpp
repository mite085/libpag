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

#include <algorithm>
#include <cmath>
#include <cstdio>
#include <cstdlib>
#include <filesystem>
#include <fstream>
#include <iostream>
#include <string>
#include <vector>
#include "base/utils/MathUtil.h"
#include "pagx/TextLayout.h"
#include "pagx/html/HTMLWriter.h"
#if defined(PAG_BUILD_HTML) || defined(PAG_BUILD_PPT)
#include "pagx/utils/MemZipWriter.h"
#endif
#include "pagx/nodes/Animation.h"
#include "pagx/nodes/Group.h"
#include "pagx/nodes/Image.h"
#include "pagx/nodes/ImagePattern.h"
#include "pagx/nodes/SolidColor.h"
#include "pagx/runtime/Matrix3DDecompose.h"
#include "pagx/runtime/MatrixDecompose.h"
#include "pagx/svg/SVGBlendMode.h"
#include "pagx/types/Alignment.h"
#include "pagx/types/Arrangement.h"
#include "pagx/types/Padding.h"
#include "pagx/utils/Base64.h"
#include "pagx/utils/ExporterUtils.h"
#include "pagx/utils/ImageMime.h"
#include "pagx/utils/ResourcePath.h"
#include "pagx/utils/StringParser.h"
#include "pagx/utils/StringUtils.h"
#include "renderer/LineBreaker.h"
#include "tgfx/core/Data.h"
#include "tgfx/core/ImageCodec.h"

namespace pagx {

using pag::DegreesToRadians;
using pag::FloatNearlyZero;

void HTMLWriterContext::addWarning(std::string message) {
  if (warnings != nullptr) {
    warnings->push_back(std::move(message));
  } else {
    std::cerr << message << std::endl;
  }
}

bool HTMLWriterContext::writeResource(const std::string& relativePath, const void* bytes,
                                      size_t size, std::string* errorMsg) {
  if (zipWriter != nullptr) {
#if defined(PAG_BUILD_HTML) || defined(PAG_BUILD_PPT)
    std::string error;
    bool ok = zipWriter->write(staticImgUrlPrefix + relativePath, bytes, size, &error);
    if (!ok) {
      if (zipWriteError.empty()) {
        zipWriteError = error.empty() ? "failed to write ZIP entry: " + relativePath : error;
      }
      if (errorMsg) {
        *errorMsg = error;
      }
    }
    return ok;
#else
    if (errorMsg) {
      *errorMsg = "HTML ZIP export requires PAG_BUILD_HTML or PAG_BUILD_PPT.";
    }
    return false;
#endif
  }
  if (staticImgDir.empty()) {
    return false;
  }
  std::string dir = staticImgDir;
  std::string name = relativePath;
  size_t slash = relativePath.find_last_of('/');
  if (slash != std::string::npos) {
    dir += "/" + relativePath.substr(0, slash);
    name = relativePath.substr(slash + 1);
  }
  std::error_code ec;
  std::filesystem::create_directories(dir, ec);
  if (ec) {
    if (errorMsg) {
      *errorMsg = "failed to create directory: " + dir;
    }
    return false;
  }
  std::ofstream f(dir + "/" + name, std::ios::binary);
  if (!f.is_open()) {
    if (errorMsg) {
      *errorMsg = "failed to open output file: " + dir + "/" + name;
    }
    return false;
  }
  f.write(reinterpret_cast<const char*>(bytes), static_cast<std::streamsize>(size));
  if (!f.good()) {
    if (errorMsg) {
      *errorMsg = "write error after opening file: " + dir + "/" + name;
    }
    return false;
  }
  return true;
}

//==============================================================================
// Color Conversion
//==============================================================================

void ColorToRGB(const Color& color, int& r, int& g, int& b) {
  r = std::clamp(static_cast<int>(std::round(color.red * 255.0f)), 0, 255);
  g = std::clamp(static_cast<int>(std::round(color.green * 255.0f)), 0, 255);
  b = std::clamp(static_cast<int>(std::round(color.blue * 255.0f)), 0, 255);
}

std::string ColorToHex(const Color& color) {
  if (color.colorSpace == ColorSpace::DisplayP3) {
    return "color(display-p3 " + CssFloatToString(color.red) + " " + CssFloatToString(color.green) +
           " " + CssFloatToString(color.blue) + ")";
  }
  int r = 0, g = 0, b = 0;
  ColorToRGB(color, r, g, b);
  char buf[8] = {};
  snprintf(buf, sizeof(buf), "#%02X%02X%02X", r, g, b);
  return buf;
}

// SVG attributes (stop-color, flood-color, fill, stroke) do not support the CSS color() function.
// For DisplayP3 colors, approximate by treating the P3 channel values as sRGB.
std::string ColorToSVGHex(const Color& color) {
  int r = 0, g = 0, b = 0;
  ColorToRGB(color, r, g, b);
  char buf[8] = {};
  snprintf(buf, sizeof(buf), "#%02X%02X%02X", r, g, b);
  return buf;
}

std::string ColorToRGBA(const Color& color, float extra) {
  float a = color.alpha * extra;
  if (color.colorSpace == ColorSpace::DisplayP3) {
    return "color(display-p3 " + CssFloatToString(color.red) + " " + CssFloatToString(color.green) +
           " " + CssFloatToString(color.blue) + " / " + CssFloatToString(a) + ")";
  }
  if (a >= 1.0f) {
    return ColorToHex(color);
  }
  int r = 0, g = 0, b = 0;
  ColorToRGB(color, r, g, b);
  return "rgba(" + std::to_string(r) + "," + std::to_string(g) + "," + std::to_string(b) + "," +
         CssFloatToString(a) + ")";
}

//==============================================================================
// Image Utilities
//==============================================================================

// DetectImageMime now lives in pagx/utils/ImageMime so PAGXExporter / SVGExporter
// can sniff image data without pulling in the HTML writer. The declaration kept
// in pagx/html/HTMLWriter.h forwards to that shared implementation.

std::string EscapeCSSUrl(const std::string& url) {
  std::string r;
  r.reserve(url.size());
  for (char c : url) {
    if (c == ')' || c == '(' || c == '\'' || c == '"' || c == ' ' || c == '\\') {
      r += '\\';
    }
    r += c;
  }
  return r;
}

// Returns true when url has no scheme (relative path), or has a scheme on the safe allow-list
// (http, https, data). Everything else (file://, javascript:, vbscript:, etc.) is rejected.
static bool IsSafeImageUrl(const std::string& url) {
  auto scheme = ToLowerAscii(GetUriScheme(url));
  if (scheme.empty()) {
    return true;
  }
  return scheme == "http" || scheme == "https" || scheme == "data";
}

// Returns the basename of `path` restricted to filesystem-safe ASCII ([A-Za-z0-9_.-]). Any
// other byte (path separators, whitespace, non-ASCII) is replaced with '_'. Used when copying
// external image files into staticImgDir; combined with the same-source dedup cache, this
// prevents a crafted filePath from escaping the destination directory through path-traversal
// sequences.
static std::string SanitizeBasename(const std::string& path) {
  size_t slash = path.find_last_of("/\\");
  std::string base = (slash == std::string::npos) ? path : path.substr(slash + 1);
  std::string out;
  out.reserve(base.size());
  for (char c : base) {
    auto uc = static_cast<unsigned char>(c);
    bool allowed = (uc >= 'A' && uc <= 'Z') || (uc >= 'a' && uc <= 'z') ||
                   (uc >= '0' && uc <= '9') || c == '_' || c == '.' || c == '-';
    out += allowed ? c : '_';
  }
  if (out.empty() || out == "." || out == "..") {
    out = "img";
  }
  return out;
}

// Splits a filename into (stem, extension-including-dot). For "logo.png" returns ("logo",
// ".png"); for "no_dot" returns ("no_dot", ""); for ".hidden" returns (".hidden", "").
static std::pair<std::string, std::string> SplitStemExt(const std::string& filename) {
  size_t dot = filename.find_last_of('.');
  if (dot == std::string::npos || dot == 0) {
    return {filename, std::string()};
  }
  return {filename.substr(0, dot), filename.substr(dot)};
}

// Copies the external image file referenced by `srcPath` into the writer's staticImgDir, and
// returns the relative URL the HTML should reference. Same-source paths are copied at most
// once per document via ctx->externalImageCopies; distinct sources sharing a basename receive
// disambiguated names (e.g. "logo.png", "logo_1.png", ...) tracked in
// ctx->resourceClaimedNames. Returns an empty string when the destination cannot be
// prepared or the file cannot be copied — the caller falls back to inlining.
static std::string CopyExternalImageToStaticDir(const std::string& srcPath,
                                                HTMLWriterContext* ctx) {
  if (!ctx || ctx->staticImgDir.empty()) {
    return {};
  }
  std::error_code ec;
  auto absSrc = std::filesystem::weakly_canonical(srcPath, ec);
  std::string keyPath = ec ? srcPath : absSrc.string();

  auto cached = ctx->externalImageCopies.find(keyPath);
  if (cached != ctx->externalImageCopies.end()) {
    return ctx->staticImgUrlPrefix + cached->second;
  }

  std::filesystem::create_directories(ctx->staticImgDir, ec);
  if (ec) {
    return {};
  }

  std::string baseName = SanitizeBasename(srcPath);
  auto [stem, ext] = SplitStemExt(baseName);
  std::string candidate = baseName;
  for (int suffix = 1; !ctx->claimResourceName(candidate); suffix++) {
    candidate = stem + "_" + std::to_string(suffix) + ext;
  }

  std::filesystem::path dst = std::filesystem::path(ctx->staticImgDir) / candidate;
  std::filesystem::copy_file(srcPath, dst, std::filesystem::copy_options::overwrite_existing, ec);
  if (ec) {
    return {};
  }
  ctx->externalImageCopies[keyPath] = candidate;
  return ctx->staticImgUrlPrefix + candidate;
}

namespace {

// Image::data takes precedence. A base64 data URI in filePath is decoded before
// a non-empty filePath is read from disk.
std::shared_ptr<tgfx::Data> GetImageBytes(const Image* image) {
  if (image == nullptr) {
    return nullptr;
  }
  if (image->data) {
    return tgfx::Data::MakeWithoutCopy(image->data->bytes(), image->data->size());
  }
  if (!image->filePath.empty()) {
    auto decoded = DecodeBase64DataURI(image->filePath);
    if (decoded) {
      return tgfx::Data::MakeWithCopy(decoded->bytes(), decoded->size());
    }
    return tgfx::Data::MakeFromFile(image->filePath);
  }
  return nullptr;
}

}  // namespace

std::string GetImageSrc(const Image* image, HTMLWriterContext* ctx) {
  if (ctx != nullptr && ctx->zipWriter != nullptr) {
    auto cached = ctx->externalImageAssets.find(image);
    if (cached != ctx->externalImageAssets.end()) {
      return ctx->staticImgUrlPrefix + cached->second;
    }
    auto bytes = GetImageBytes(image);
    if (bytes && bytes->size() > 0) {
      auto mime = DetectImageMime(bytes->bytes(), bytes->size());
      if (mime != nullptr) {
        std::string filename = ctx->nextId("img") + "." + ImageMimeToExtension(mime);
        std::string error;
        if (ctx->writeResource(filename, bytes->bytes(), bytes->size(), &error)) {
          ctx->externalImageAssets[image] = filename;
          return ctx->staticImgUrlPrefix + filename;
        }
      }
    }
    return {};  // No bytes readable or unrecognized format → empty src degrade
  }
  if (image->data) {
    auto mime = DetectImageMime(image->data->bytes(), image->data->size());
    if (!mime) {
      return {};
    }
    return "data:" + std::string(mime) + ";base64," +
           Base64Encode(image->data->bytes(), image->data->size());
  }
  if (!IsSafeImageUrl(image->filePath)) {
    return {};
  }
  if (IsLocalFilePath(image->filePath)) {
    auto codec = tgfx::ImageCodec::MakeFrom(image->filePath);
    if (codec) {
      // Preferred path: copy the file alongside the HTML output (under staticImgDir) and
      // emit a relative URL. Keeps the HTML small and lets browsers cache the image
      // separately. Falls through to base64 inlining when staticImgDir is unset or the
      // copy fails, so callers that omit staticImgDir still get a self-contained HTML.
      auto copiedUrl = CopyExternalImageToStaticDir(image->filePath, ctx);
      if (!copiedUrl.empty()) {
        return copiedUrl;
      }
      // Re-read the file bytes directly — ImageCodec decodes lazily, so we cannot pull the raw
      // encoded bytes out of it. Use a plain std::ifstream to slurp the file.
      std::ifstream f(image->filePath, std::ios::binary | std::ios::ate);
      if (f.good()) {
        auto sz = f.tellg();
        f.seekg(0, std::ios::beg);
        std::vector<uint8_t> buf(static_cast<size_t>(sz));
        if (f.read(reinterpret_cast<char*>(buf.data()), sz)) {
          auto mime = DetectImageMime(buf.data(), buf.size());
          if (mime) {
            return "data:" + std::string(mime) + ";base64," + Base64Encode(buf.data(), buf.size());
          }
        }
      }
    }
    return IsRelativeFilePath(image->filePath) ? EscapeCSSUrl(image->filePath) : std::string{};
  }
  return EscapeCSSUrl(image->filePath);
}

std::pair<int, int> GetImageNativeSize(const Image* image) {
  if (!image) {
    return {0, 0};
  }
  std::shared_ptr<tgfx::ImageCodec> codec;
  if (image->data && image->data->size() > 0) {
    auto td = tgfx::Data::MakeWithCopy(image->data->bytes(), image->data->size());
    codec = tgfx::ImageCodec::MakeFrom(std::move(td));
  } else if (!image->filePath.empty()) {
    codec = tgfx::ImageCodec::MakeFrom(image->filePath);
  }
  if (!codec) {
    return {0, 0};
  }
  return {codec->width(), codec->height()};
}

//==============================================================================
// CSS Gradient Stops
//==============================================================================

std::string CSSStops(const std::vector<ColorStop*>& stops) {
  if (stops.empty()) {
    return "transparent,transparent";
  }
  // Skip any null elements — malformed PAGX inputs can leave entries as nullptr.
  const ColorStop* firstValid = nullptr;
  for (auto* s : stops) {
    if (s) {
      firstValid = s;
      break;
    }
  }
  if (!firstValid) {
    return "transparent,transparent";
  }
  if (stops.size() == 1) {
    auto c = ColorToRGBA(firstValid->color);
    auto pct = CssFloatToString(firstValid->offset * 100.0f);
    return c + " " + pct + "%," + c + " " + pct + "%";
  }
  std::string r;
  r.reserve(stops.size() * 32);
  bool first = true;
  for (size_t i = 0; i < stops.size(); i++) {
    if (!stops[i]) {
      continue;
    }
    if (!first) {
      r += ',';
    }
    first = false;
    r += ColorToRGBA(stops[i]->color);
    r += ' ';
    r += CssFloatToString(stops[i]->offset * 100.0f);
    r += '%';
  }
  return r;
}

//==============================================================================
// Matrix & Transform
//==============================================================================

std::string MatrixToCSS(const Matrix& m) {
  std::string r = "matrix(";
  r += CssFloatToString(m.a) + ',' + CssFloatToString(m.b) + ',' + CssFloatToString(m.c) + ',' +
       CssFloatToString(m.d) + ',' + CssFloatToString(m.tx) + ',' + CssFloatToString(m.ty) + ')';
  return r;
}

// Matrix3D values need more precision than the four decimals CssFloatToString keeps: the projection
// row of a perspective distance d holds -1/d, which rounds to 0 for d >= 40000 and silently drops
// the perspective in the browser. The decomposed 3D component values use the same precision so the
// emitted functions recompose to the source matrix closely enough for pixel-equivalent rendering.
static std::string Matrix3DValueToString(float value) {
  if (!std::isfinite(value) || value == 0.0f) {
    return "0";
  }
  char buffer[32] = {};
  std::snprintf(buffer, sizeof(buffer), "%.9g", value);
  return buffer;
}

static std::string CSSFloatText(float value, float* emitted) {
  auto text = CssFloatToString(value);
  *emitted = static_cast<float>(std::strtod(text.c_str(), nullptr));
  return text;
}

static std::string CSSDoubleText(double value, double* emitted) {
  auto text = Matrix3DValueToString(static_cast<float>(value));
  *emitted = std::strtod(text.c_str(), nullptr);
  return text;
}

static std::string CSSLengthText(double value, double* emitted) {
  auto text = CSSDoubleText(value, emitted);
  if (*emitted == 0.0) {
    return "0";
  }
  return text + "px";
}

bool MatrixCoefficientMatches(double actual, double expected) {
  const double scale = std::max(std::abs(actual), std::abs(expected));
  return std::abs(actual - expected) <= 1.0e-5 * scale + 1.0e-7;
}

bool AffineCoefficientMatches(double actual, double expected) {
  const double scale = std::max(std::abs(actual), std::abs(expected));
  return std::abs(actual - expected) <= 5.0e-4 * scale + 1.0e-7;
}

static bool MatrixValuesMatch(const Matrix3D& actual, const Matrix3D& expected) {
  for (int i = 0; i < 16; ++i) {
    if (!MatrixCoefficientMatches(actual.values[i], expected.values[i])) {
      return false;
    }
  }
  return true;
}

std::string PreciseMatrixToCSS(const Matrix& m) {
  return "matrix(" + Matrix3DValueToString(m.a) + ',' + Matrix3DValueToString(m.b) + ',' +
         Matrix3DValueToString(m.c) + ',' + Matrix3DValueToString(m.d) + ',' +
         Matrix3DValueToString(m.tx) + ',' + Matrix3DValueToString(m.ty) + ')';
}

static float ParseCSSFloat(const std::string& text) {
  return static_cast<float>(std::strtod(text.c_str(), nullptr));
}

static bool AffineValuesMatch(const Matrix& m, float a, float b, float c, float d, float tx,
                              float ty) {
  return AffineCoefficientMatches(a, m.a) && AffineCoefficientMatches(b, m.b) &&
         AffineCoefficientMatches(c, m.c) && AffineCoefficientMatches(d, m.d) &&
         AffineCoefficientMatches(tx, m.tx) && AffineCoefficientMatches(ty, m.ty);
}

static void AppendCSSFunction(std::string& css, const std::string& function) {
  if (!css.empty()) {
    css += ' ';
  }
  css += function;
}

static void TranslateMatrix3D(Matrix3D* matrix, const double translation[3]) {
  for (int row = 0; row < 4; ++row) {
    const int column3 = 12 + row;
    matrix->values[column3] += matrix->values[row] * static_cast<float>(translation[0]) +
                               matrix->values[4 + row] * static_cast<float>(translation[1]) +
                               matrix->values[8 + row] * static_cast<float>(translation[2]);
  }
}

std::string DecomposeMatrixToCSS(const Matrix& m) {
  auto components = DecomposeAffine(m.a, m.b, m.c, m.d, m.tx, m.ty);
  const float degrees = components.rotation * 180.0f / static_cast<float>(M_PI);
  const float skewDegrees = components.skew * 180.0f / static_cast<float>(M_PI);
  const bool hasTranslate = !FloatNearlyZero(m.tx) || !FloatNearlyZero(m.ty);
  const bool hasRotation = !FloatNearlyZero(degrees);
  const bool hasSkew = !FloatNearlyZero(components.skew);
  const bool scaleXOne = FloatNearlyZero(components.scaleX - 1.0f);
  const bool scaleYOne = FloatNearlyZero(components.scaleY - 1.0f);
  const bool hasScale = !scaleXOne || !scaleYOne;

  DecomposedMatrix emitted = {};
  std::string r;
  if (hasTranslate) {
    AppendCSSFunction(r, "translate(" + CSSFloatText(m.tx, &emitted.translateX) + "px, " +
                             CSSFloatText(m.ty, &emitted.translateY) + "px)");
  }
  if (hasRotation) {
    float emittedDegrees = 0.0f;
    AppendCSSFunction(r, "rotate(" + CSSFloatText(degrees, &emittedDegrees) + "deg)");
    emitted.rotation = emittedDegrees * static_cast<float>(M_PI) / 180.0f;
  }
  if (hasSkew) {
    float emittedSkew = 0.0f;
    AppendCSSFunction(r, "skewX(" + CSSFloatText(skewDegrees, &emittedSkew) + "deg)");
    emitted.skew = emittedSkew * static_cast<float>(M_PI) / 180.0f;
  }
  if (hasScale) {
    AppendCSSFunction(r, "scale(" + CSSFloatText(components.scaleX, &emitted.scaleX) + ", " +
                             CSSFloatText(components.scaleY, &emitted.scaleY) + ")");
  } else {
    emitted.scaleX = 1.0f;
    emitted.scaleY = 1.0f;
  }
  float ra = 1.0f;
  float rb = 0.0f;
  float rc = 0.0f;
  float rd = 1.0f;
  float rtx = 0.0f;
  float rty = 0.0f;
  RecomposeAffine(emitted, &ra, &rb, &rc, &rd, &rtx, &rty);
  if (!AffineCoefficientMatches(ra, m.a) || !AffineCoefficientMatches(rb, m.b) ||
      !AffineCoefficientMatches(rc, m.c) || !AffineCoefficientMatches(rd, m.d) ||
      !AffineCoefficientMatches(rtx, m.tx) || !AffineCoefficientMatches(rty, m.ty)) {
    return PreciseMatrixToCSS(m);
  }
  return r;
}

std::string MatrixTransformToCSS(const Matrix& m) {
  // Decompose into simpler CSS transform functions when possible.
  bool hasTranslate = !FloatNearlyZero(m.tx) || !FloatNearlyZero(m.ty);

  // Pure translation: translate(tx, ty)
  bool isPureTranslation = FloatNearlyZero(m.a - 1.0f) && FloatNearlyZero(m.b) &&
                           FloatNearlyZero(m.c) && FloatNearlyZero(m.d - 1.0f);
  if (isPureTranslation) {
    if (!hasTranslate) {
      if (AffineValuesMatch(m, 1.0f, 0.0f, 0.0f, 1.0f, 0.0f, 0.0f)) {
        return {};
      }
    } else {
      auto translateX = CssFloatToString(m.tx);
      auto translateY = CssFloatToString(m.ty);
      std::string r = "translate(" + translateX + "px," + translateY + "px)";
      if (AffineValuesMatch(m, 1.0f, 0.0f, 0.0f, 1.0f, ParseCSSFloat(translateX),
                            ParseCSSFloat(translateY))) {
        return r;
      }
    }
  }

  // Uniform scale + rotation: matrix has the form [a, b, -b, a] (i.e. a==d, b==-c).
  // This covers pure scale (b==0) and pure rotation (a²+b²==1) as special cases.
  bool isUniformScaleRotation = FloatNearlyZero(m.a - m.d) && FloatNearlyZero(m.b + m.c);
  if (isUniformScaleRotation) {
    float s = std::sqrt(m.a * m.a + m.b * m.b);
    float angle = std::atan2(m.b, m.a) * 180.0f / static_cast<float>(M_PI);

    std::string r;
    if (hasTranslate) {
      r += "translate(" + CssFloatToString(m.tx) + "px," + CssFloatToString(m.ty) + "px)";
    }
    if (!FloatNearlyZero(angle)) {
      if (!r.empty()) {
        r += ' ';
      }
      r += "rotate(" + CssFloatToString(angle) + "deg)";
    }
    if (!FloatNearlyZero(s - 1.0f)) {
      if (!r.empty()) {
        r += ' ';
      }
      r += "scale(" + CssFloatToString(s) + ")";
    }
    if (!r.empty()) {
      const float emittedTX = hasTranslate ? ParseCSSFloat(CssFloatToString(m.tx)) : 0.0f;
      const float emittedTY = hasTranslate ? ParseCSSFloat(CssFloatToString(m.ty)) : 0.0f;
      const float emittedAngle =
          FloatNearlyZero(angle) ? 0.0f : ParseCSSFloat(CssFloatToString(angle));
      const float emittedScale =
          FloatNearlyZero(s - 1.0f) ? 1.0f : ParseCSSFloat(CssFloatToString(s));
      DecomposedMatrix emitted = {};
      emitted.translateX = emittedTX;
      emitted.translateY = emittedTY;
      emitted.rotation = emittedAngle * static_cast<float>(M_PI) / 180.0f;
      emitted.scaleX = emittedScale;
      emitted.scaleY = emittedScale;
      float ra = 1.0f, rb = 0.0f, rc = 0.0f, rd = 1.0f, rtx = 0.0f, rty = 0.0f;
      RecomposeAffine(emitted, &ra, &rb, &rc, &rd, &rtx, &rty);
      if (AffineValuesMatch(m, ra, rb, rc, rd, rtx, rty)) {
        return r;
      }
    }
  }

  // Non-uniform scale (b==0, c==0 but a!=d): scale(sx, sy)
  bool isNonUniformScale = FloatNearlyZero(m.b) && FloatNearlyZero(m.c);
  if (isNonUniformScale) {
    std::string r;
    if (hasTranslate) {
      r += "translate(" + CssFloatToString(m.tx) + "px," + CssFloatToString(m.ty) + "px)";
    }
    bool sxOne = FloatNearlyZero(m.a - 1.0f);
    bool syOne = FloatNearlyZero(m.d - 1.0f);
    if (!sxOne || !syOne) {
      if (!r.empty()) {
        r += ' ';
      }
      if (sxOne && !syOne) {
        r += "scaleY(" + CssFloatToString(m.d) + ")";
      } else if (!sxOne && syOne) {
        r += "scaleX(" + CssFloatToString(m.a) + ")";
      } else if (FloatNearlyZero(m.a - m.d)) {
        r += "scale(" + CssFloatToString(m.a) + ")";
      } else {
        r += "scale(" + CssFloatToString(m.a) + "," + CssFloatToString(m.d) + ")";
      }
    }
    if (!r.empty()) {
      const float emittedTX = hasTranslate ? ParseCSSFloat(CssFloatToString(m.tx)) : 0.0f;
      const float emittedTY = hasTranslate ? ParseCSSFloat(CssFloatToString(m.ty)) : 0.0f;
      float emittedScaleX = sxOne ? 1.0f : ParseCSSFloat(CssFloatToString(m.a));
      float emittedScaleY = syOne ? 1.0f : ParseCSSFloat(CssFloatToString(m.d));
      if (!sxOne && !syOne && FloatNearlyZero(m.a - m.d)) {
        emittedScaleY = emittedScaleX;
      }
      if (AffineValuesMatch(m, emittedScaleX, 0.0f, 0.0f, emittedScaleY, emittedTX, emittedTY)) {
        return r;
      }
    }
  }

  // Fallback: decompose into the translate / rotate / skew / scale order the animated matrix
  // channel uses, so the authored components stay readable instead of one opaque matrix.
  auto decomposed = DecomposeMatrixToCSS(m);
  if (!decomposed.empty()) {
    return decomposed;
  }
  return PreciseMatrixToCSS(m);
}

std::string Matrix3DToCSS(const Matrix3D& m) {
  std::string r = "matrix3d(";
  for (int i = 0; i < 16; i++) {
    if (i > 0) {
      r += ',';
    }
    r += Matrix3DValueToString(m.values[i]);
  }
  r += ')';
  return r;
}

std::string AnchoredMatrix3DToCSS(const Matrix3D& matrix, const Point& anchor, float anchorZ) {
  if (anchor.x == 0.0f && anchor.y == 0.0f && anchorZ == 0.0f) {
    return Matrix3DToCSS(matrix);
  }
  double emittedX = 0.0;
  double emittedY = 0.0;
  double emittedZ = 0.0;
  auto leadX = CSSLengthText(anchor.x, &emittedX);
  auto leadY = CSSLengthText(anchor.y, &emittedY);
  auto leadZ = CSSLengthText(anchorZ, &emittedZ);
  auto tailX = CSSLengthText(-anchor.x, &emittedX);
  auto tailY = CSSLengthText(-anchor.y, &emittedY);
  auto tailZ = CSSLengthText(-anchorZ, &emittedZ);
  std::string css;
  AppendCSSFunction(css, "translate3d(" + leadX + ", " + leadY + ", " + leadZ + ")");
  AppendCSSFunction(css, Matrix3DToCSS(matrix));
  AppendCSSFunction(css, "translate3d(" + tailX + ", " + tailY + ", " + tailZ + ")");
  return css;
}

Matrix3DFunctionsShape DeriveMatrix3DFunctionsShape(const Matrix3DComponents& components,
                                                    const float rotationDegrees[3],
                                                    const Point& anchor, float anchorZ) {
  Matrix3DFunctionsShape shape = {};
  const float perspective = static_cast<float>(components.perspective);
  shape.perspective = !FloatNearlyZero(perspective);
  const float leadX = static_cast<float>(components.translate[0]) + anchor.x;
  const float leadY = static_cast<float>(components.translate[1]) + anchor.y;
  const float leadZ = static_cast<float>(components.translate[2]) + anchorZ;
  shape.translate = !FloatNearlyZero(leadX) || !FloatNearlyZero(leadY) || !FloatNearlyZero(leadZ);
  for (int i = 0; i < 3; ++i) {
    shape.rotation[i] = !FloatNearlyZero(rotationDegrees[i]);
  }
  const float skewX = static_cast<float>(components.skew[0]);
  shape.skewX = !FloatNearlyZero(skewX);
  const float scaleX = static_cast<float>(components.scale[0]);
  const float scaleY = static_cast<float>(components.scale[1]);
  const float scaleZ = static_cast<float>(components.scale[2]);
  shape.scale = scaleX != 1.0f || scaleY != 1.0f || scaleZ != 1.0f;
  shape.scale3d = shape.scale && scaleZ != 1.0f;
  shape.uniformScale = shape.scale && !shape.scale3d && scaleX == scaleY;
  return shape;
}

bool BuildMatrix3DFunctionsCSS(const Matrix3DComponents& components, const float rotationDegrees[3],
                               const Point& anchor, float anchorZ, const Matrix3D& target,
                               const Matrix3DFunctionsShape& shape, std::string* css) {
  if (css == nullptr) {
    return false;
  }
  if (!FloatNearlyZero(static_cast<float>(components.skew[1]))) {
    return false;
  }
  for (int i = 0; i < 3; ++i) {
    if (!std::isfinite(components.translate[i]) || !std::isfinite(components.scale[i]) ||
        !std::isfinite(rotationDegrees[i])) {
      return false;
    }
  }
  if (!std::isfinite(components.skew[0]) || !std::isfinite(components.skew[1]) ||
      !std::isfinite(components.perspective) || components.perspective < 0 ||
      !std::isfinite(anchor.x) || !std::isfinite(anchor.y) || !std::isfinite(anchorZ)) {
    return false;
  }
  const float perspective = static_cast<float>(components.perspective);
  const float skewX = static_cast<float>(components.skew[0]);
  if (shape.perspective != !FloatNearlyZero(perspective) ||
      shape.skewX != !FloatNearlyZero(skewX)) {
    return false;
  }
  Matrix3DComponents emitted = {};
  std::string result;
  if (shape.perspective) {
    double emittedPerspective = 0.0;
    auto text = CSSDoubleText(perspective, &emittedPerspective);
    // Chromium clamps perspective() distances below 1px to 1px, so a smaller distance cannot be
    // spelled as a function list that matches the source matrix.
    if (emittedPerspective > 0.0f && emittedPerspective < 1.0f) {
      return false;
    }
    emitted.perspective = emittedPerspective;
    AppendCSSFunction(result, "perspective(" + text + "px)");
  }
  const float leadX = static_cast<float>(components.translate[0]) + anchor.x;
  const float leadY = static_cast<float>(components.translate[1]) + anchor.y;
  const float leadZ = static_cast<float>(components.translate[2]) + anchorZ;
  const bool hasTranslate =
      !FloatNearlyZero(leadX) || !FloatNearlyZero(leadY) || !FloatNearlyZero(leadZ);
  if (shape.translate) {
    auto textX = CSSLengthText(leadX, &emitted.translate[0]);
    auto textY = CSSLengthText(leadY, &emitted.translate[1]);
    auto textZ = CSSLengthText(leadZ, &emitted.translate[2]);
    AppendCSSFunction(result, "translate3d(" + textX + ", " + textY + ", " + textZ + ")");
  } else if (hasTranslate) {
    return false;
  }
  static const int rotationOrder[3] = {2, 1, 0};
  static const char* rotationNames[3] = {"rotateX", "rotateY", "rotateZ"};
  for (int index = 0; index < 3; ++index) {
    const int axis = rotationOrder[index];
    const float angle = rotationDegrees[axis];
    if (shape.rotation[axis]) {
      double emittedAngle = 0.0;
      auto text = CSSDoubleText(angle, &emittedAngle);
      emitted.rotation[axis] = emittedAngle;
      AppendCSSFunction(result, std::string(rotationNames[axis]) + "(" + text + "deg)");
    } else if (!FloatNearlyZero(angle)) {
      return false;
    }
  }
  if (shape.skewX) {
    double emittedSkew = 0.0;
    auto text = CSSDoubleText(skewX, &emittedSkew);
    emitted.skew[0] = emittedSkew;
    AppendCSSFunction(result, "skewX(" + text + "deg)");
  }
  const float scaleX = static_cast<float>(components.scale[0]);
  const float scaleY = static_cast<float>(components.scale[1]);
  const float scaleZ = static_cast<float>(components.scale[2]);
  if (shape.scale) {
    double emittedX = 0.0;
    double emittedY = 0.0;
    double emittedZ = 0.0;
    auto textX = CSSDoubleText(scaleX, &emittedX);
    auto textY = CSSDoubleText(scaleY, &emittedY);
    auto textZ = CSSDoubleText(scaleZ, &emittedZ);
    if (!shape.scale3d) {
      if (emittedZ != 1.0) {
        return false;
      }
      emitted.scale[2] = 1.0f;
      if (shape.uniformScale) {
        if (emittedX != emittedY) {
          return false;
        }
        emitted.scale[0] = emittedX;
        emitted.scale[1] = emittedX;
        AppendCSSFunction(result, "scale(" + textX + ")");
      } else {
        emitted.scale[0] = emittedX;
        emitted.scale[1] = emittedY;
        AppendCSSFunction(result, "scale(" + textX + ", " + textY + ")");
      }
    } else {
      emitted.scale[0] = emittedX;
      emitted.scale[1] = emittedY;
      emitted.scale[2] = emittedZ;
      AppendCSSFunction(result, "scale3d(" + textX + ", " + textY + ", " + textZ + ")");
    }
  } else {
    if (scaleX != 1.0f || scaleY != 1.0f || scaleZ != 1.0f) {
      return false;
    }
    emitted.scale[0] = 1.0f;
    emitted.scale[1] = 1.0f;
    emitted.scale[2] = 1.0f;
  }
  const bool hasAnchor = anchor.x != 0.0f || anchor.y != 0.0f || anchorZ != 0.0f;
  double emittedTail[3] = {};
  if (hasAnchor) {
    auto textX = CSSLengthText(-anchor.x, &emittedTail[0]);
    auto textY = CSSLengthText(-anchor.y, &emittedTail[1]);
    auto textZ = CSSLengthText(-anchorZ, &emittedTail[2]);
    AppendCSSFunction(result, "translate3d(" + textX + ", " + textY + ", " + textZ + ")");
  }
  Matrix3D composed = {};
  if (!ComposeMatrix3DComponents(emitted, &composed)) {
    return false;
  }
  if (hasAnchor) {
    TranslateMatrix3D(&composed, emittedTail);
  }
  if (!MatrixValuesMatch(composed, target)) {
    return false;
  }
  *css = result;
  return true;
}

std::string Matrix3DTransformToCSS(const Matrix3D& m) {
  Matrix3DComponents components = {};
  if (!Matrix3DComponentsFromMatrix(m, &components)) {
    return Matrix3DToCSS(m);
  }
  const float rotationDegrees[3] = {static_cast<float>(components.rotation[0]),
                                    static_cast<float>(components.rotation[1]),
                                    static_cast<float>(components.rotation[2])};
  const auto shape = DeriveMatrix3DFunctionsShape(components, rotationDegrees, Point{}, 0.0f);
  std::string css;
  if (!BuildMatrix3DFunctionsCSS(components, rotationDegrees, Point{}, 0.0f, m, shape, &css)) {
    return Matrix3DToCSS(m);
  }
  if (css.empty()) {
    return "translate3d(0, 0, 0)";
  }
  return css;
}

//==============================================================================
// Blend Mode & Layout
//==============================================================================

const char* BlendModeToMixBlendMode(BlendMode mode) {
  auto svgStr = BlendModeToSVGString(mode);
  if (svgStr) {
    return svgStr;
  }
  if (mode == BlendMode::PlusLighter) {
    return "plus-lighter";
  }
  if (mode == BlendMode::PlusDarker) {
    // CSS has no direct equivalent for PlusDarker; approximate with darken.
    return "darken";
  }
  return nullptr;
}

std::string LayerTransformCSS(const Layer* layer) {
  // Every branch applies the anchor pivot, so the exported CSS matches the renderer.
  // A non-finite matrix3D is ignored by the renderer, so it must not reach the CSS either.
  if (!layer->matrix3D.isIdentity() && IsFiniteMatrix3D(layer->matrix3D)) {
    return Matrix3DTransformToCSS(
        ApplyAnchorToMatrix(layer->matrix3D, layer->anchor, layer->anchorZ));
  }
  bool hasMatrix = !layer->matrix.isIdentity() && IsFiniteMatrix(layer->matrix);
  // Transform components compose with the complete authored x / y / z (the perspective applies
  // outside the translation), so the caller emits only the generated layout slot as left / top.
  if (!hasMatrix && HasLayerTransformComponents(layer)) {
    return Matrix3DTransformToCSS(BuildLayerTransform3DWithAnchor(layer));
  }
  // Generated layout is emitted as the outer left/top slot. Keep authored x/y in the local
  // transform only on axes where layout supplied a separate position.
  Matrix m = hasMatrix ? layer->matrix : Matrix::Identity();
  if (!hasMatrix) {
    auto layoutPosition = layer->layoutPosition();
    float x = std::isnan(layoutPosition.x) ? 0 : layer->x;
    float y = std::isnan(layoutPosition.y) ? 0 : layer->y;
    if (x != 0 || y != 0) {
      m = Matrix::Translate(x, y) * m;
    }
  }
  if (layer->z != 0) {
    const auto lifted = LiftMatrixToMatrix3D(m, layer->z);
    return Matrix3DTransformToCSS(ApplyAnchorToMatrix(lifted, layer->anchor, layer->anchorZ));
  }
  // Lift to 3D so the pivot goes through the same code path as every other branch; a 2D layer has
  // an identity projection row, so only the translation column changes and it can be folded back.
  const auto anchored =
      ApplyAnchorToMatrix(LiftMatrixToMatrix3D(m, 0.0f), layer->anchor, layer->anchorZ);
  m.tx = anchored.values[12];
  m.ty = anchored.values[13];
  if (m.isIdentity()) {
    return {};
  }
  return MatrixTransformToCSS(m);
}

//==============================================================================
// Text & Font
//==============================================================================

CSSFontProps ParseFontStyleToCSS(const std::string& fontStyle) {
  CSSFontProps props;
  if (fontStyle.empty()) {
    return props;
  }
  // OpenType weight keyword → CSS font-weight mapping. Ordered longest-first within each
  // weight class so "SemiBold" is checked before "Bold", avoiding substring false positives.
  static const struct {
    const char* keyword;
    int weight;
  } weightMap[] = {
      {"ExtraLight", 200}, {"UltraLight", 200}, {"Hairline", 100},  {"Thin", 100},
      {"Light", 300},      {"Medium", 500},     {"SemiBold", 600},  {"Semibold", 600},
      {"DemiBold", 600},   {"ExtraBold", 800},  {"UltraBold", 800}, {"Black", 900},
      {"Heavy", 900},      {"Bold", 700},
  };
  for (const auto& entry : weightMap) {
    if (fontStyle.find(entry.keyword) != std::string::npos) {
      props.weight = entry.weight;
      break;
    }
  }
  if (fontStyle.find("Italic") != std::string::npos) {
    props.italic = true;
  } else if (fontStyle.find("Oblique") != std::string::npos) {
    props.oblique = true;
  }
  return props;
}

const char* AlignmentToCSS(Alignment alignment) {
  switch (alignment) {
    case Alignment::Start:
      return "flex-start";
    case Alignment::Center:
      return "center";
    case Alignment::End:
      return "flex-end";
    case Alignment::Stretch:
      return "stretch";
  }
  return "stretch";
}

const char* ArrangementToCSS(Arrangement arrangement) {
  switch (arrangement) {
    case Arrangement::Start:
      return "flex-start";
    case Arrangement::Center:
      return "center";
    case Arrangement::End:
      return "flex-end";
    case Arrangement::SpaceBetween:
      return "space-between";
    case Arrangement::SpaceEvenly:
      return "space-evenly";
    case Arrangement::SpaceAround:
      return "space-around";
  }
  return "flex-start";
}

std::string PaddingToCSS(const Padding& padding) {
  if (FloatNearlyZero(padding.right - padding.left) &&
      FloatNearlyZero(padding.bottom - padding.top) &&
      FloatNearlyZero(padding.top - padding.left)) {
    return CssFloatToString(padding.top) + "px";
  }
  if (FloatNearlyZero(padding.top - padding.bottom) &&
      FloatNearlyZero(padding.left - padding.right)) {
    return CssFloatToString(padding.top) + "px " + CssFloatToString(padding.right) + "px";
  }
  return CssFloatToString(padding.top) + "px " + CssFloatToString(padding.right) + "px " +
         CssFloatToString(padding.bottom) + "px " + CssFloatToString(padding.left) + "px";
}

bool TextStartsWithRTL(const std::string& utf8Text) {
  // Walk the UTF-8 string and return true if the first Unicode codepoint with a strong BiDi
  // directional type is RTL (Hebrew, Arabic, or other RTL scripts). This matches the UAX#9
  // P2 paragraph-direction algorithm's "first strong character" rule so the HTML
  // `direction:rtl` CSS property is added on exactly the same TextBox containers that tgfx
  // marks as RTL paragraphs.
  const unsigned char* p = reinterpret_cast<const unsigned char*>(utf8Text.c_str());
  const unsigned char* end = p + utf8Text.size();
  while (p < end) {
    uint32_t cp = 0;
    if (*p < 0x80) {
      cp = *p++;
    } else if ((*p & 0xE0) == 0xC0 && p + 1 < end) {
      cp = ((*p & 0x1F) << 6) | (p[1] & 0x3F);
      p += 2;
    } else if ((*p & 0xF0) == 0xE0 && p + 2 < end) {
      cp = ((*p & 0x0F) << 12) | ((p[1] & 0x3F) << 6) | (p[2] & 0x3F);
      p += 3;
    } else if ((*p & 0xF8) == 0xF0 && p + 3 < end) {
      cp = ((*p & 0x07) << 18) | ((p[1] & 0x3F) << 12) | ((p[2] & 0x3F) << 6) | (p[3] & 0x3F);
      p += 4;
    } else {
      p++;
      continue;
    }
    // Skip neutral/weak characters (spaces, digits, punctuation) that don't determine direction.
    // Hebrew block: U+0590–U+05FF
    // Arabic block: U+0600–U+06FF, U+0750–U+077F, U+08A0–U+08FF
    // Arabic Supplement/Extended: U+0600–U+08FF covers most cases
    // Arabic Presentation Forms: U+FB1D–U+FDFF, U+FE70–U+FEFF
    if ((cp >= 0x0590 && cp <= 0x05FF) || (cp >= 0x0600 && cp <= 0x08FF) ||
        (cp >= 0xFB1D && cp <= 0xFDFF) || (cp >= 0xFE70 && cp <= 0xFEFF)) {
      return true;
    }
    // Latin letters and CJK are strongly LTR — stop scanning on the first strong LTR character.
    if ((cp >= 0x0041 && cp <= 0x007A) || (cp >= 0x00C0 && cp <= 0x02AF) ||
        (cp >= 0x0400 && cp <= 0x052F) || (cp >= 0x4E00 && cp <= 0x9FFF) ||
        (cp >= 0xAC00 && cp <= 0xD7AF)) {
      return false;
    }
    // Digits, spaces, and other neutrals: keep scanning.
  }
  return false;
}

void ReportSkippedAnimationTarget(HTMLWriterContext& ctx, const Animation& animation,
                                  const Node& target, const std::string& reason) {
  if (!ctx.animation.reportedAnimationSkips.insert({&animation, &target}).second) {
    return;
  }
  ctx.addWarning("HTMLExporter: warning: animation '" +
                 (animation.id.empty() ? std::string("<unnamed>") : animation.id) +
                 "' cannot drive target '" +
                 (target.id.empty() ? std::string("<unnamed>") : target.id) +
                 "' and was skipped: " + reason + ". Other animations on that target are kept.");
}

void ReportSkippedAnimationMount(HTMLWriterContext& ctx, const Animation& animation,
                                 const Node& target, const std::string& reason) {
  if (!ctx.animation.reportedAnimationSkips.insert({&animation, &target}).second) {
    return;
  }
  ctx.addWarning(
      "HTMLExporter: warning: animation '" +
      (animation.id.empty() ? std::string("<unnamed>") : animation.id) + "' cannot drive target '" +
      (target.id.empty() ? std::string("<unnamed>") : target.id) + "' and was skipped: " + reason +
      ". The animations sharing this mount are skipped together.");
}

}  // namespace pagx
