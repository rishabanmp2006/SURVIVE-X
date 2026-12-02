#pragma once
#include <math.h>
#include <stdint.h>

inline float dialDifference(float target, float current) {
  return fmodf(target - current + 540.f, 360.f) - 180.f;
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
