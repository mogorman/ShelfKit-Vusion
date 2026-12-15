// Host stub for Arduino.h - just what hub.cpp needs (a clock and an RNG).
#ifndef ARDUINO_STUB_H
#define ARDUINO_STUB_H
#include <stdint.h>
#include <string.h>
#include <stdio.h>

extern uint32_t g_ms;
static inline uint32_t millis() { return g_ms; }
static inline unsigned long random() { return 0; }   // deterministic: no jitter
#endif
