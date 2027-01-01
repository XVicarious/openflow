# TODO Notes (parsed from todo.txt)

## Warps
- [x] **Input**: Warps are nearly impossible on mobile portrait (must drag off-board to the opposite portal without lifting). Follow FlowFree: when the line is drawn into a portal, emit it from the opposite portal.
  - [x] Same for 3D Voxel Layers (it already shows where the line CAN come out on click).
- [x] **Visuals**: Warps look like lines drawn to the side. Make them distinct, with no effects (too busy).
- [x] **Difficulty curve**: Warps pack should start easier. FlowFree uses one warp for the first 30 levels, then 2, and so on. Warps should vary more by direction and position.
  - Reference screenshots are in the repo folder. Delete them when done.

## Bugs
- [x] Labels don't work in Numbered Endpoints mode.
- [x] Shapes pack: "cross" and "corners" are identical boards (6x6 variant at least).
- [x] 3D levels: lines are flat. They should get the same shadow treatment as the grid spaces.
- [x] 3D Shapes pack, levels 10/12: the blue dot renders fully on top of the orange. It should be tucked away, and obstructed parts shadowed like the unseen endpoints in rotatable 3D objects.

## Visual / UX improvements
- [x] Overpass weaves: make clearer how lines pass over and under, like bridges or Celtic knots.
- [x] Rotatable 3D objects: the dot glow should apply to hidden dots to show where they are (design unclear).
- [x] Infinity knots: integrate the crossing point more into the level display.
- [x] Mobile top bar is too crowded to show the pack name and rules.
  - [x] Show rules in plain English rather than snake_case.
- [x] Some colors are extremely hard to tell apart (screenshot in the repo folder).
- [x] Breaking a line turns it reddish, which is confusing next to the red, pink and orange colors. Use a pattern instead.

## Future ideas (low priority)
- [ ] A "mega"-style pack with an absurd number of 5x5 levels. Add an achievement for beating it perfectly, and maybe an average time per level.

## Added later
- [x] Time Trial should be its own distinct mode, not a toggle at the bottom (as discussed for daily quests).
- [x] Add an "In Progress" filter for achievements.
