#pragma once
#include <math.h>
#include <stdint.h>

inline float dialDifference(float target, float current) {
  return fmodf(target - current + 540.f, 360.f) - 180.f;
}

inline bool dialFresh(uint32_t deadline, uint32_t now) {
  return int32_t(deadline - now) > 0;
}
