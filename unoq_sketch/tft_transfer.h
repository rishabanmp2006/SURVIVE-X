#pragma once
#include <stdint.h>

// ZephyrSPI::transfer overwrites its input with received bytes. Keep the
// compositing canvas intact and put RGB565 on the wire in ILI9341 byte order.
template <typename Bus>
void transferPixelRows(Bus &bus, const uint16_t *pixels, unsigned stride,
                       unsigned width, unsigned rows, uint8_t (&wire)[640]) {
  for (unsigned row = 0; row < rows; ++row) {
    for (unsigned x = 0; x < width; ++x) {
      wire[2*x] = pixels[x] >> 8;
      wire[2*x+1] = pixels[x] & 255;
    }
    bus.transfer(wire, 2*width);
    if (row + 1 < rows) pixels += stride;
  }
}
