# TODO

1. **Pack immutability** – Guarantee published packs can't change (or at least stop me before I regenerate/overwrite one). Ideas: refuse to overwrite an existing pack file without an explicit `--force`; record a content hash per pack and verify on load/startup; read-only file perms.
2. **Mounted volume for packs** – Mount packs as a Docker volume (docker-compose) instead of baking them into the image.
3. **Pack management in admin UI** – List/upload/inspect/delete/publish packs. Reuse parts of the staging packs UI.
4. **Investigate achievement bugs (e.g. Golden Pack)** – Suspect regenerated levels cause a mismatch between the level in the pack and the level that was solved. Consider storing a level hash when marking a level solved, and compare against the current pack level (invalidate or migrate on mismatch). Relates to item 1.

5. **Level-type presentation & onboarding** – Cousin sent a bridge level screenshot saying "I see what that piece is for" (unclear what he meant; the bridge presentation could be unclear). Review how each level type/piece is presented visually. Consider dead-simple introduction levels for each type (e.g. a bridge level with a trivially obvious solution). Keep the explore-don't-explain philosophy: teach through level design, not text, but avoid frustration and confusion.
