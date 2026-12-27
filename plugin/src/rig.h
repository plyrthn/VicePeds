#pragma once
// Jiggle, blinking and a microphone mouth for custom characters that come with a .rig file (rigfile.h), on ViceHook's
// bone overrides.
#include <string>

#include <windows.h>

namespace rig {

struct Settings {
    int jiggle = 100;  // spring strength, percent
    bool on = true;
    bool mic = false;
    int hold = 0;  // a face shape held for checking (1-based), 0: none
};
extern Settings settings;

// Every frame. PATH: the .rig of the character the player is, empty when the player is not one with a rig.
void tick(const std::wstring& path);
// The held shape's name, or "Auto".
std::string shapeName();
// Holds the next shape, after the last one none.
void nextShape();
// Stops the microphone before a plugin reload unloads the code its thread runs.
void shutdown();

}  // namespace rig
