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
#include <string>
#include "base/utils/MathUtil.h"
#include "pagx/html/HTMLWriter.h"
#include "pagx/html/animation/HTMLAnimationChannelTypes.h"
#include "pagx/html/animation/HTMLAnimationCssParts.h"
#include "pagx/html/animation/HTMLAnimationTransformCss.h"
#include "pagx/nodes/Channel.h"
#include "pagx/nodes/Layer.h"
#include "pagx/runtime/Matrix3DDecompose.h"
#include "pagx/utils/LayerTransformUtils.h"
#include "pagx/utils/StringParser.h"

namespace pagx {
namespace html_animation {

namespace {

void Append3DAnchor(std::string& tf, float x, float y, float z) {
  AppendTransformPart(tf, "translate3d(" + CssFloatToString(x) + "px, " + CssFloatToString(y) +
                              "px, " + CssFloatToString(z) + "px)");
}

void AppendProjection(std::string& tf, const BundleChannelSet& chSet, const Layer* hostLayer,
                      Frame t) {
  float persist = EvalFloatChannel(chSet.layerPerspectiveCh, t, hostLayer->perspective);
  if (persist > 0.0f) {
    AppendTransformPart(tf, "perspective(" + CssFloatToString(persist) + "px)");
  }
}

void AppendSlotTranslation(std::string& tf, const DomTargetBundle& bundle,
                           const BundleChannelSet& chSet, const Layer* hostLayer, Frame t) {
  float z = EvalFloatChannel(chSet.layerZCh, t, hostLayer->z);
  // The in-plane position is a channel like any other: taking the authored x/y here dropped a
  // slide the moment the same layer also rotated in 3D (x 0->100 with rotation.y 0->30 exported as
  // `rotateY(...)` alone, so the layer never moved).
  // A Layer binds its position as LayerX/LayerY, a Group as GroupPosX/GroupPosY: both feed the
  // same translate slot.
  const Channel* xCh = chSet.xCh != nullptr ? chSet.xCh : chSet.posXCh;
  const Channel* yCh = chSet.yCh != nullptr ? chSet.yCh : chSet.posYCh;
  // The animated tag drops `left`/`top` (the 3D list carries the translation), so the base has to
  // come from the resolved position rather than the authored x/y attributes - a layer placed with
  // `left`/`top` has x/y at 0 and would otherwise jump to the origin.
  // Same source the static writer uses once a layer carries transform components: the resolved
  // layout position, which is what `left`/`top` would have carried.
  // `renderPosition()`/`layoutPosition()` read the live `x`/`y`, which the animation state has
  // already overwritten with the value at the sampling frame; the authored `left`/`top` still hold
  // the box's origin, so prefer them and fall back to the live position.
  // A flex item is already placed by its container: folding the slot position into the transform
  // put a second copy of the slot on screen, so the box showed up one slot to the right of where it
  // belongs. Only a driven x/y channel may translate such a layer.
  // The transform carries two things the tag does not: the layout slot (what `left`/`right`/centre
  // resolved to) and the layer's own local `x`/`y`. Using `left` as the base of the animated value
  // dropped the local part, so a layer at left 100 with x 20 rendered at 100 instead of 120; a flex
  // item is already placed by its container, so its slot stays out. Same split the 2D pose route
  // makes.
  bool placedByFlex = bundle.primaryHostPlacedByFlex;
  auto layoutPos = hostLayer->layoutPosition();
  float slotX = placedByFlex || std::isnan(layoutPos.x) ? 0.0f : layoutPos.x;
  float slotY = placedByFlex || std::isnan(layoutPos.y) ? 0.0f : layoutPos.y;
  float px = slotX + EvalFloatChannel(xCh, t, hostLayer->x);
  float py = slotY + EvalFloatChannel(yCh, t, hostLayer->y);
  if (!FloatNearlyZero(px) || !FloatNearlyZero(py) || !FloatNearlyZero(z) ||
      chSet.layerZCh != nullptr || xCh != nullptr || yCh != nullptr) {
    AppendTransformPart(tf, "translate3d(" + CssFloatToString(px) + "px, " + CssFloatToString(py) +
                                "px, " + CssFloatToString(z) + "px)");
  }
}

void AppendRotation(std::string& tf, const BundleChannelSet& chSet, const Layer* hostLayer,
                    Frame t) {
  float rx = EvalFloatChannel(chSet.layerRotXCh, t, hostLayer->rotationX);
  float ry = EvalFloatChannel(chSet.layerRotYCh, t, hostLayer->rotationY);
  // These have to come from the channels too: a 3D layer that also animates its in-plane rotation
  // (or skew / scale) used to keep the authored value here, so the spin simply vanished from the
  // transform - a 13.5 degree rotation was rendered as none.
  float rz = EvalFloatChannel(chSet.rotCh, t, hostLayer->rotationZ);
  // Composition order matters: the runtime builds Rz * Ry * Rx (measured: that order reproduces the
  // reference while every other one drifts by several percent).
  if (chSet.rotCh != nullptr || !FloatNearlyZero(rz)) {
    AppendTransformPart(tf, "rotateZ(" + CssFloatToString(rz) + "deg)");
  }
  if (!FloatNearlyZero(ry) || chSet.layerRotYCh != nullptr) {
    AppendTransformPart(tf, "rotateY(" + CssFloatToString(ry) + "deg)");
  }
  if (!FloatNearlyZero(rx) || chSet.layerRotXCh != nullptr) {
    AppendTransformPart(tf, "rotateX(" + CssFloatToString(rx) + "deg)");
  }
}

void AppendShear(std::string& tf, const BundleChannelSet& chSet, const Layer* hostLayer, Frame t) {
  float skewX = EvalFloatChannel(chSet.layerSkewXCh, t, hostLayer->skewX);
  float skewY = EvalFloatChannel(chSet.layerSkewYCh, t, hostLayer->skewY);
  if (chSet.layerSkewXCh != nullptr || chSet.layerSkewYCh != nullptr || !FloatNearlyZero(skewX) ||
      !FloatNearlyZero(skewY)) {
    AppendTransformPart(
        tf, "skew(" + CssFloatToString(skewX) + "deg, " + CssFloatToString(skewY) + "deg)");
  }
}

void AppendScale(std::string& tf, const BundleChannelSet& chSet, const Layer* hostLayer, Frame t) {
  float scaleX = EvalFloatChannel(chSet.scaleXCh, t, hostLayer->scaleX);
  float scaleY = EvalFloatChannel(chSet.scaleYCh, t, hostLayer->scaleY);
  if (chSet.scaleXCh != nullptr || chSet.scaleYCh != nullptr || !FloatNearlyZero(scaleX - 1.0f) ||
      !FloatNearlyZero(scaleY - 1.0f)) {
    AppendTransformPart(
        tf, "scale(" + CssFloatToString(scaleX) + ", " + CssFloatToString(scaleY) + ")");
  }
}

bool SameChannelValue(float first, float second) {
  const float scale = std::max(1.0f, std::max(std::abs(first), std::abs(second)));
  return std::abs(first - second) <= 1.0e-6f * scale;
}

double QuaternionAbsDot(const Quaternion& first, const Quaternion& second) {
  const double dot =
      first.x * second.x + first.y * second.y + first.z * second.z + first.w * second.w;
  const double lengthFirst =
      std::sqrt(first.x * first.x + first.y * first.y + first.z * first.z + first.w * first.w);
  const double lengthSecond = std::sqrt(second.x * second.x + second.y * second.y +
                                        second.z * second.z + second.w * second.w);
  if (lengthFirst <= 1.0e-12 || lengthSecond <= 1.0e-12) {
    return 0.0;
  }
  return std::abs(dot) / (lengthFirst * lengthSecond);
}

// Decomposes a 4x4 pose into the same P * T * R * K * S function list the component channels emit,
// reusing the runtime's DecomposeMatrix3D through Matrix3DComponentsFromMatrix. The anchor is kept
// as its own forward and trailing translate pair so the browser interpolates the un-anchored body;
// the output is only used when the rounded functions reproduce the anchored matrix.
std::string FormatDecomposedMatrix3DCss(const Matrix3D& matrix, const Point& anchor, float anchorZ,
                                        const Matrix3DFunctionsShape* fixedShape,
                                        Matrix3DAngleState* angleState) {
  const auto anchored = ApplyAnchorToMatrix(matrix, anchor, anchorZ);
  Matrix3DComponents components = {};
  if (!Matrix3DComponentsFromMatrix(matrix, &components, true)) {
    return AnchoredMatrix3DToCSS(matrix, anchor, anchorZ);
  }
  Matrix3DAngleState nextState = angleState != nullptr ? *angleState : Matrix3DAngleState{};
  float rotationDegrees[3] = {};
  for (int i = 0; i < 3; ++i) {
    const float raw = static_cast<float>(components.rotation[i]);
    rotationDegrees[i] =
        UnwrapMatrixAngle(raw, angleState != nullptr ? &nextState.axes[i] : nullptr);
  }
  const auto shape = fixedShape != nullptr ? *fixedShape
                                           : DeriveMatrix3DFunctionsShape(
                                                 components, rotationDegrees, anchor, anchorZ);
  std::string css;
  if (!BuildMatrix3DFunctionsCSS(components, rotationDegrees, anchor, anchorZ, anchored, shape,
                                 &css)) {
    return AnchoredMatrix3DToCSS(matrix, anchor, anchorZ);
  }
  if (angleState != nullptr) {
    *angleState = nextState;
  }
  if (css.empty()) {
    css = "translate3d(0, 0, 0)";
  }
  return css;
}

}  // namespace

Matrix3DChannelPlan BuildMatrix3DChannelPlan(const BundleChannelSet& chSet, const Layer* hostLayer,
                                             const std::set<Frame>& stopTimes) {
  Matrix3DChannelPlan plan = {};
  const Channel* channel = chSet.layerMatrix3DCh;
  if (channel == nullptr || channel->valueType() != ChannelValueType::Matrix3D ||
      hostLayer == nullptr || stopTimes.empty()) {
    return plan;
  }
  Matrix3DFunctionsShape shape = {};
  bool initialized = false;
  bool uniformScale = true;
  float firstPerspective = 0.0f;
  float firstSkewX = 0.0f;
  int rotationAxis = -1;
  Quaternion previousRotation = {0, 0, 0, 1};
  bool hasPreviousRotation = false;
  for (Frame stop : stopTimes) {
    const Frame t = EvalFrameFor(chSet, stop);
    const Matrix3D matrix = EvalMatrix3DChannel(channel, t, hostLayer->matrix3D);
    Matrix3DComponents components = {};
    if (!Matrix3DComponentsFromMatrix(matrix, &components, true)) {
      return plan;
    }
    const float rotationDegrees[3] = {static_cast<float>(components.rotation[0]),
                                      static_cast<float>(components.rotation[1]),
                                      static_cast<float>(components.rotation[2])};
    const auto anchored = ApplyAnchorToMatrix(matrix, hostLayer->anchor, hostLayer->anchorZ);
    const auto keyShape = DeriveMatrix3DFunctionsShape(components, rotationDegrees,
                                                       hostLayer->anchor, hostLayer->anchorZ);
    std::string css;
    if (!BuildMatrix3DFunctionsCSS(components, rotationDegrees, hostLayer->anchor,
                                   hostLayer->anchorZ, anchored, keyShape, &css)) {
      return plan;
    }
    const float perspective = FloatNearlyZero(static_cast<float>(components.perspective))
                                  ? 0.0f
                                  : static_cast<float>(components.perspective);
    const float skewX = FloatNearlyZero(static_cast<float>(components.skew[0]))
                            ? 0.0f
                            : static_cast<float>(components.skew[0]);
    if (!initialized) {
      firstPerspective = perspective;
      firstSkewX = skewX;
      initialized = true;
    } else if (!SameChannelValue(perspective, firstPerspective) ||
               !SameChannelValue(skewX, firstSkewX)) {
      return plan;
    }
    int keyAxis = -1;
    for (int i = 0; i < 3; ++i) {
      if (keyShape.rotation[i]) {
        if (keyAxis != -1) {
          return plan;
        }
        keyAxis = i;
      }
    }
    if (keyAxis != -1) {
      if (rotationAxis != -1 && rotationAxis != keyAxis) {
        return plan;
      }
      rotationAxis = keyAxis;
    }
    const auto rotation =
        QuaternionFromEulerXYZDegrees(rotationDegrees[0], rotationDegrees[1], rotationDegrees[2]);
    if (hasPreviousRotation && QuaternionAbsDot(previousRotation, rotation) <= 1.0e-4) {
      return plan;
    }
    previousRotation = rotation;
    hasPreviousRotation = true;
    shape.perspective = shape.perspective || keyShape.perspective;
    shape.translate = shape.translate || keyShape.translate;
    for (int i = 0; i < 3; ++i) {
      shape.rotation[i] = shape.rotation[i] || keyShape.rotation[i];
    }
    shape.skewX = shape.skewX || keyShape.skewX;
    shape.scale = shape.scale || keyShape.scale;
    shape.scale3d = shape.scale3d || keyShape.scale3d;
    if (keyShape.scale && !keyShape.uniformScale) {
      uniformScale = false;
    }
  }
  shape.uniformScale = shape.scale && !shape.scale3d && uniformScale;
  Matrix3DAngleState angleState = {};
  for (Frame stop : stopTimes) {
    const Frame t = EvalFrameFor(chSet, stop);
    const Matrix3D matrix = EvalMatrix3DChannel(channel, t, hostLayer->matrix3D);
    Matrix3DComponents components = {};
    if (!Matrix3DComponentsFromMatrix(matrix, &components, true)) {
      return plan;
    }
    float rotationDegrees[3] = {};
    for (int i = 0; i < 3; ++i) {
      rotationDegrees[i] =
          UnwrapMatrixAngle(static_cast<float>(components.rotation[i]), &angleState.axes[i]);
    }
    const auto anchored = ApplyAnchorToMatrix(matrix, hostLayer->anchor, hostLayer->anchorZ);
    std::string css;
    if (!BuildMatrix3DFunctionsCSS(components, rotationDegrees, hostLayer->anchor,
                                   hostLayer->anchorZ, anchored, shape, &css)) {
      return plan;
    }
  }
  plan.decomposable = true;
  plan.shape = shape;
  return plan;
}

void EmitStaticMatrix3DCssAtFrame(const Layer& hostLayer, std::string& decls,
                                  Matrix3DAngleState* matrix3DAngle) {
  AppendCssDecl(decls, "transform",
                FormatDecomposedMatrix3DCss(hostLayer.matrix3D, hostLayer.anchor, hostLayer.anchorZ,
                                            nullptr, matrix3DAngle));
}

void EmitTransform3DCssAtFrame(const DomTargetBundle& bundle, const BundleChannelSet& chSet,
                               const Layer* hostLayer, Frame t, std::string& decls,
                               bool& needsZeroOrigin, Matrix3DChannelState* matrix3DState) {
  // PAGX composes P * T * T(anchor) * L * T(-anchor), with the projection outermost. A CSS function
  // list in the same order reproduces it exactly: `perspective()` is the projection, the anchor is
  // spelled out as a translate pair so no transform-origin conjugation applies, and the pose
  // functions interpolate the way the runtime re-composes each frame instead of relying on matrix
  // decomposition.
  std::string tf;
  if (chSet.layerMatrix3DCh != nullptr) {
    Matrix3D matrix = EvalMatrix3DChannel(chSet.layerMatrix3DCh, t, hostLayer->matrix3D);
    if (matrix3DState == nullptr || !matrix3DState->plan.decomposable) {
      AppendCssDecl(decls, "transform",
                    AnchoredMatrix3DToCSS(matrix, hostLayer->anchor, hostLayer->anchorZ));
    } else {
      AppendCssDecl(decls, "transform",
                    FormatDecomposedMatrix3DCss(matrix, hostLayer->anchor, hostLayer->anchorZ,
                                                &matrix3DState->plan.shape, &matrix3DState->angle));
    }
    needsZeroOrigin = true;
    return;
  }
  AppendProjection(tf, chSet, hostLayer, t);
  AppendSlotTranslation(tf, bundle, chSet, hostLayer, t);
  // The anchor conjugates the affine part only; spelling it out keeps the projection outside.
  float anchorX = EvalFloatChannel(chSet.anchorXCh, t, hostLayer->anchor.x);
  float anchorY = EvalFloatChannel(chSet.anchorYCh, t, hostLayer->anchor.y);
  float anchorZ = EvalFloatChannel(chSet.anchorZCh, t, hostLayer->anchorZ);
  bool hasAnchor =
      !FloatNearlyZero(anchorX) || !FloatNearlyZero(anchorY) || !FloatNearlyZero(anchorZ);
  if (hasAnchor) {
    Append3DAnchor(tf, anchorX, anchorY, anchorZ);
  }
  AppendRotation(tf, chSet, hostLayer, t);
  AppendShear(tf, chSet, hostLayer, t);
  AppendScale(tf, chSet, hostLayer, t);
  if (hasAnchor) {
    Append3DAnchor(tf, -anchorX, -anchorY, -anchorZ);
  }
  if (tf.empty()) {
    return;
  }
  AppendCssDecl(decls, "transform", tf);
  needsZeroOrigin = true;
}

}  // namespace html_animation
}  // namespace pagx
