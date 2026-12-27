# Opening a VRChat .unitypackage

Drop the package on the importer. Unity isn't needed; Blender is.

In Unity: right-click the avatar's prefab, Export Package, keep "Include dependencies" ticked.

What is taken from the package:

- the prefab (or scene) with a VRC Avatar Descriptor. With several, the importer asks which one.
- variants and nested prefabs: what is shown or hidden, removed parts, material swaps, blend shape weights
- materials by name when a slot is empty
- clothes with a skeleton of their own, merged by bone name the way Modular Avatar does it
- the humanoid bone mapping set up in Unity
- lilToon / Poiyomi shadow colour, matcap and glow, for the importer's "Look: From its shader"

Left out, with a note under Check fit:

- props held by constraints
- see-through layers over the eyes (the game draws everything solid)
- models that aren't FBX

Parts the prefab has switched off (what a toggle would turn on) are listed, and you can turn any of them on for
this character. For two outfits in game, save two characters and swap between them with "Play as".

Also carried over:

- expressions: clips that only pose face shapes become switches under F3, Character extras (approximate: only the
  lids and lips have bones)
- props: a mesh a clip switches on and off, hanging on one bone of the head, chest, back or a hand, gets a switch there
  too (one a place; clothes that bend with the body can't be switched)
- eyes: the model's eye bones move the game's eyeballs, so they look around

- blink and mouth: the descriptor's viseme and blink shapes go through the fit, and when the character is built
  they become moves of face bones in its `.rig` file (close to the shapes, not exact)
- PhysBones: with any, a woman's character has "Jiggle" ticked. The swing is the plugin's own, not your settings

Not carried over: body animations, clothing toggles, menu layout, contacts and eye tracking. VRCFury and other build-time tools only
run inside Unity, so what they add isn't there. For those, bake the avatar in Unity first.

Limits: assets must be saved as text (Unity's default), and locked shaders lose their settings' names.
Check that you are allowed to use the avatar in a game.

`python test_package.py` checks the reader, `python ../characters/test_face.py` the face fit.
