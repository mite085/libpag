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
//  license is distributed on an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND,
//  either express or implied. see the license for the specific language governing permissions
//  and limitations under the license.
//
/////////////////////////////////////////////////////////////////////////////////////////////////

#pragma once

namespace pagx {

// HTML round-trip document-shell protocol.
//
// A full HTML export wraps the document layers in two plain elements:
//
//   body > viewport div > root div > document layers
//
// The viewport wrapper provides a common containing block, and the root wrapper carries the
// canvas clip (overflow:hidden). Both are required by the browser rendering, so they stay in the
// exported HTML. They must not become business Layers when the exporter's own HTML is imported
// again; otherwise a fixed set of wrapper Layers is added on every round-trip.
//
// The wrappers are identified by reserved author `name` attributes because html-snapshot rebuilds
// the DOM from computed styles and strips `data-pagx-*`. This protocol spans three places and must
// be changed together:
//   - HTMLExporter writes the markers on the full-document wrappers.
//   - tools/html-snapshot forwards author `name` attributes through snapshot rebuilds.
//   - HTMLParserContext consumes the markers and unwraps the shell instead of creating Layers.
inline constexpr const char* HTML_DOCUMENT_VIEWPORT_MARKER = "__pagx_viewport__";
inline constexpr const char* HTML_DOCUMENT_ROOT_MARKER = "__pagx_root__";

}  // namespace pagx
