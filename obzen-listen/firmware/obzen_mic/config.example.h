// Copy this file to config.h in the same folder and fill it in. Git ignores config.h.
#pragma once

// The code the app asks for the first time it links to the mic. Anyone nearby who knows it can link the mic to their phone.
constexpr char PAIR_CODE[] = "1234";

// Ground L/R for slot 0 (left), or connect L/R to 3V3 for slot 1 (right).
constexpr size_t MIC_SLOT = 0;
// Gain: 16 = unity, 15 = 2x, 14 = 4x. Increase this number if Serial Monitor shows clipping.
constexpr int MIC_SHIFT = 15;
