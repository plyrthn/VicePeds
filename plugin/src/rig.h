#pragma once
// Jiggle, blinking and a microphone mouth for custom characters that come with a .rig file (rigfile.h), on ViceHook's
// bone overrides.
#include <string>
#include <vector>

#include <windows.h>

namespace rig {

struct Settings {
    int jiggle = 100;  // spring strength, percent
    // by part (kJiggleParts), percent of what the .rig says
    int bounce[3] = {100, 100, 100};
    int firm[3] = {100, 100, 100};
    bool on = true;
    bool mic = false;
    int hold = 0;  // a face shape held for checking (1-based), 0: none
};
extern Settings settings;
inline constexpr const char* kJiggleParts[3] = {"Breast", "Butt", "Hair"};
// Whether the current character has springs for that part.
bool swings(int part);

// Every frame. PATH: the .rig of the character the player is, empty when the player is not one with a rig.
void tick(const std::wstring& path);
// The held shape's name, or "Auto".
std::string shapeName();
// Holds the next shape, after the last one none.
void nextShape();

struct Choice {
    int id;
    std::string name;
    bool on;
};
std::vector<Choice> expressions();  // the face clips of the character you are now
void toggleExpression(int id);
std::vector<Choice> parts();  // its switchable props
void togglePart(int id);
// Stops the microphone before a plugin reload unloads the code its thread runs.
void shutdown();

}  // namespace rig
