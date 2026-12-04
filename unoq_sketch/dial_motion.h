#pragma once
#include <math.h>
#include <stdint.h>

inline float dialNorm360(float deg) {
  float r = fmodf(deg, 360.0f);
  return r < 0.0f ? r + 360.0f : r;
}

inline float dialDifference(float target, float current) {
  float d = dialNorm360(target - current);
  return d >= 180.0f ? d - 360.0f : d;
}

inline float dialStep(float target, float current, uint32_t elapsedMs) {
  float diff = dialDifference(target, current);
  float magnitude = fabsf(diff);
  float step = fminf(magnitude, fminf(0.55f * elapsedMs,
                         fmaxf(0.5f, magnitude * elapsedMs / 88.0f)));
  return dialNorm360(current + copysignf(step, diff));
}

inline bool dialFresh(uint32_t deadline, uint32_t now) {
  return int32_t(deadline - now) > 0;
}

struct ParsedOp {
  uint8_t kind;   // 'r', 'l', 't', 'p', 'a'
  uint8_t flags;  // 't': scale, 'r': hasStroke
  uint16_t color;
  uint16_t color2;
  int16_t a, b, c, d;
  int16_t minY, maxY;
  uint32_t expiry;
};
